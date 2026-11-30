"""飞书 / 企业微信主动触达 L2 通道插件（ADR 0027；L14 设计稿第 5.8 节收紧）。

- 把管家晨报、会前 30 分钟速览、长期静默追踪动态与拍板提醒格式化为飞书 Interactive Card
  与企业微信 Template Card，只发给主人自己；
- IM 里不拍板：拍板卡只带「在玄圃里查看」，回调里的批准、驳回一律返回「请在玄圃里拍板」，
  不改任何记录（在 IM 里拍板要接 ``Gate.resolve``，是第 3 波的事）；
- 卡片按钮带 HMAC-SHA256 签名，签名密钥按租户存在 ``SecretVault``（名字 ``im-outreach-hmac``），
  不落数据目录；派发响应里不带签名；
- 没配发送器时拒绝挂载，``DryRunChannelTransport`` 只给测试用；
- 绑定关系与投递回执持久化在共享的 ``PluginCollectionStore``。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
    SecretMissingError,
)
from server.kernel.ids import new_id
from server.kernel.plugins.models import BackendPluginManifest, PluginHealth

if TYPE_CHECKING:
    from server.kernel.owner.tenancy import Principal
    from server.kernel.plugins.host import PluginContext

logger = logging.getLogger(__name__)

ChannelKind = Literal["feishu", "wecom"]
CardKind = Literal["daily_brief", "pre_meeting_brief", "topic_watch", "approval_card"]

SIGNING_SECRET_NAME = "im-outreach-hmac"
"""回调签名密钥在 ``SecretVault`` 里的名字（每个租户一把）。"""

_SIGNING_SECRET_ACTOR = "system:im-outreach"
_IN_APP_LINK = "/"
_DECISION_ACTIONS = ("approve", "reject")
_VERIFIED_ACTIONS = ("view", "ignore")


class ChannelBinding(BaseModel):
    """员工的主动触达 IM 通道绑定配置。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    channel: ChannelKind
    target_id: str = Field(min_length=1, max_length=128)
    enabled: bool = True
    card_types: tuple[CardKind, ...] = ("daily_brief", "pre_meeting_brief", "topic_watch", "approval_card")


class ChannelTransport(Protocol):
    """底层 IM 卡片发送器接口（生产对接飞书/企微开放平台，测试可注入确定性记录器）。"""

    async def send_card(
        self, channel: ChannelKind, target_id: str, card_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """发送一张格式化交互卡片并返回通道回执。

        回执里可以有任何字段，但插件只保留 ``RECEIPT_FIELDS`` 里的几项：开放平台常把整张卡片
        （连同按钮里的签名）原样回显，存进投递记录或回给调用方都会泄露签名。
        """
        ...


RECEIPT_FIELDS: tuple[str, ...] = ("accepted", "mode", "channel", "message_id", "card_type")
"""投递记录与派发响应里保留的回执字段；其余（尤其是回显的卡片负载）一律丢掉。"""


def _safe_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """只留回执里的白名单字段，挡住开放平台回显的卡片与签名。"""
    return {key: receipt[key] for key in RECEIPT_FIELDS if key in receipt}


class DryRunChannelTransport:
    """只给测试用的空转发送器：只回一张本地回执，不发外网。

    生产不得用它充当发送器：插件没配发送器时拒绝挂载，而不是悄悄退回空转。
    """

    async def send_card(
        self, channel: ChannelKind, target_id: str, card_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """返回模拟已受理回执。"""
        return {
            "accepted": True,
            "mode": "dry_run",
            "channel": channel,
            "target_id": target_id,
            "card_type": card_payload.get("schema") or card_payload.get("msgtype") or "card",
        }


def sign_card_callback(secret: str, *, card_id: str, action: str, user_id: str) -> str:
    """为卡片拍板回调生成 HMAC-SHA256 防伪造签名。"""
    msg = f"{card_id}:{action}:{user_id}".encode()
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def build_feishu_card(
    *, card_id: str, card_kind: CardKind, title: str, body: str, actions: list[dict[str, str]],
) -> dict[str, Any]:
    """构造飞书 Interactive Card JSON 负载。"""
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": body[:3000]},
    ]
    if actions:
        elements.append({
            "tag": "action",
            "actions": [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": a["label"]},
                    "type": "primary" if a["action"] == "view" else "default",
                    "value": {
                        "card_id": card_id,
                        "action": a["action"],
                        "signature": a["signature"],
                    },
                }
                for a in actions
            ],
        })
    return {
        "schema": "2.0",
        "header": {"title": {"tag": "plain_text", "content": title[:100]}, "template": "blue"},
        "body": {"elements": elements},
        "meta": {"card_id": card_id, "card_kind": card_kind},
    }


def build_wecom_card(
    *, card_id: str, card_kind: CardKind, title: str, body: str, actions: list[dict[str, str]],
) -> dict[str, Any]:
    """构造企业微信 Template Card 交互卡片负载。"""
    return {
        "msgtype": "template_card",
        "template_card": {
            "card_type": "button_interaction" if actions else "text_notice",
            "main_title": {"title": title[:64]},
            "sub_title_text": body[:500],
            "task_id": card_id,
            "button_list": [
                {
                    "text": a["label"],
                    "style": 1 if a["action"] == "view" else 2,
                    "key": f"{card_id}:{a['action']}:{a['signature']}",
                }
                for a in actions
            ],
        },
        "meta": {"card_id": card_id, "card_kind": card_kind},
    }


class ImOutreachChannelPlugin:
    """L2 主动触达通道插件：向主人自己的飞书、企业微信推送卡片；拍板一律回到玄圃里做。"""

    manifest = BackendPluginManifest(
        plugin_id="im-outreach",
        version="1.0.0",
        display_name="飞书/企微主动触达通道",
        description="向飞书与企业微信推送晨报、会前速览、追踪动态与拍板提醒；拍板只在玄圃里做。",
        trust_level="in_process_verified",
        permissions=("collection.read", "collection.write", "channel.send"),
        collections=("bindings", "deliveries"),
    )

    def __init__(self, *, transport: ChannelTransport | None = None) -> None:
        """注入底层 IM 发送器；不给时插件登记得上，但挂载会被拒绝。"""
        self._transport = transport
        self._ctx: PluginContext | None = None
        # 每个租户一把锁：同一租户并发派发时只生成一把签名密钥
        self._secret_locks: dict[str, asyncio.Lock] = {}

    async def mount(self, ctx: PluginContext) -> None:
        """注册绑定管理、卡片投递、回调路由，并订阅管家主动简报事件自动外推。

        Raises:
            ConflictError: 没有配置发送器。
        """
        if self._transport is None:
            raise ConflictError("im-outreach 没有配置发送器，拒绝挂载（DryRunChannelTransport 只给测试用）")
        self._ctx = ctx
        ctx.add_route("GET", "binding", self._get_binding)
        ctx.add_route("PUT", "binding", self._put_binding)
        ctx.add_route("POST", "dispatch", self._dispatch_card)
        ctx.add_route("POST", "card-callback", self._card_callback)
        ctx.on_event("briefing.delivered", self._on_briefing_delivered)

    async def _on_briefing_delivered(self, _event_name: str, payload: dict[str, Any]) -> None:
        """监听管家晨报/会前速览/追踪信号投递事件：若该员工已绑定 IM 通道则自动推送卡片。"""
        if self._ctx is None:
            return
        who = payload.get("who")
        if who is None:
            return
        try:
            await self._dispatch_card(
                who,
                "dispatch",
                {
                    "card_kind": payload.get("card_kind", "daily_brief"),
                    "title": payload.get("title", "玄圃管家简报"),
                    "body": payload.get("body", ""),
                },
            )
        except NotFoundError:
            # 员工尚未绑定 IM 通道：不外推是预期行为，不算失败
            return
        except Exception:
            logger.warning("管家简报自动外推 IM 卡片失败", exc_info=True)

    async def health(self) -> PluginHealth:
        """探活检查。"""
        ok = self._ctx is not None
        return PluginHealth(ok=ok, detail="mounted" if ok else "unmounted", checked_at=datetime.now(UTC))

    async def unmount(self, *, drain_timeout: float = 15.0) -> None:
        """干净卸载。"""
        _ = drain_timeout
        self._ctx = None

    async def _signing_secret(self, tenant_id: str) -> str:
        """取该租户的回调签名密钥；保管库里没有时生成一把写进去。

        锁内先取后建，同一进程里同一租户并发派发只会生成一把。多个实例同时首次派发仍可能
        各写一把、后写的覆盖先写的；第一版单实例运行，接入多实例时要换成保管库的条件写入。
        """
        assert self._ctx is not None
        vault = self._ctx.platform.vault
        lock = self._secret_locks.setdefault(tenant_id, asyncio.Lock())
        async with lock:
            try:
                return await vault.get(tenant_id, SIGNING_SECRET_NAME)
            except SecretMissingError:
                generated = secrets.token_hex(32)
                await vault.put(tenant_id, SIGNING_SECRET_NAME, generated, actor=_SIGNING_SECRET_ACTOR)
                return generated

    async def _get_binding(self, who: Principal, _sub: str, _payload: dict[str, Any]) -> dict[str, Any]:
        """读取员工的 IM 通道绑定。"""
        assert self._ctx is not None
        try:
            rec = await self._ctx.collections.get(who, self.manifest.plugin_id, "bindings", "primary")
            return {"bound": True, "binding": rec.data, "version": rec.version}
        except NotFoundError:
            return {"bound": False, "binding": None}

    async def _put_binding(self, who: Principal, _sub: str, payload: dict[str, Any]) -> dict[str, Any]:
        """写入员工的 IM 通道绑定。"""
        assert self._ctx is not None
        binding = ChannelBinding.model_validate(payload)
        saved = await self._ctx.collections.put(
            who, self.manifest.plugin_id, "bindings", binding.model_dump(mode="json"), record_id="primary",
        )
        return {"bound": True, "binding": saved.data, "version": saved.version}

    async def _signed_actions(
        self, who: Principal, card_id: str, card_kind: CardKind,
    ) -> list[dict[str, str]]:
        """生成卡片按钮：拍板卡只有「在玄圃里查看」，其他卡片只有「暂不关注」，都带签名。"""
        action, label = ("view", "在玄圃里查看") if card_kind == "approval_card" else ("ignore", "暂不关注")
        secret = await self._signing_secret(who.require_tenant())
        user_id = who.user_id or who.actor
        signature = sign_card_callback(secret, card_id=card_id, action=action, user_id=user_id)
        return [{"action": action, "label": label, "signature": signature}]

    async def _dispatch_card(self, who: Principal, _sub: str, payload: dict[str, Any]) -> dict[str, Any]:
        """向员工绑定的通道投递一张卡片；响应里不带卡片负载与签名。"""
        assert self._ctx is not None and self._transport is not None
        rec = await self._ctx.collections.get(who, self.manifest.plugin_id, "bindings", "primary")
        binding = ChannelBinding.model_validate(rec.data)
        if not binding.enabled:
            return {"delivered": False, "reason": "channel_disabled"}
        card_kind: CardKind = payload.get("card_kind", "daily_brief")
        if card_kind not in binding.card_types:
            return {"delivered": False, "reason": "card_type_muted"}
        title = str(payload.get("title") or "").strip()
        body = str(payload.get("body") or "").strip()
        if not title or not body:
            raise InvalidRequestError("卡片投递必须提供非空 title 与 body")

        card_id = new_id("imc")
        actions = await self._signed_actions(who, card_id, card_kind)
        builder = build_feishu_card if binding.channel == "feishu" else build_wecom_card
        card_payload = builder(card_id=card_id, card_kind=card_kind, title=title, body=body, actions=actions)
        receipt = _safe_receipt(
            await self._transport.send_card(binding.channel, binding.target_id, card_payload)
        )
        await self._ctx.collections.put(
            who,
            self.manifest.plugin_id,
            "deliveries",
            {
                "card_id": card_id,
                "channel": binding.channel,
                "card_kind": card_kind,
                "title": title,
                "status": "sent",
                "receipt": receipt,
            },
            record_id=card_id,
        )
        # 签名只进发给 IM 的卡片，不回给调用方
        return {
            "delivered": True,
            "card_id": card_id,
            "channel": binding.channel,
            "receipt": receipt,
            "actions": [{"action": a["action"], "label": a["label"]} for a in actions],
        }

    async def _card_callback(self, who: Principal, _sub: str, payload: dict[str, Any]) -> dict[str, Any]:
        """处理卡片按钮回调：批准、驳回指回玄圃；查看只回现状；暂不关注计入提醒习惯。"""
        assert self._ctx is not None
        card_id = str(payload.get("card_id") or "").strip()
        action = str(payload.get("action") or "").strip()
        if action in _DECISION_ACTIONS:
            # 拍板只在玄圃的「等我」里做：不验签、不改记录
            return {"status": "refused", "message": "请在玄圃里拍板", "link": _IN_APP_LINK, "card_id": card_id}
        sig = str(payload.get("signature") or "").strip()
        if not card_id or action not in _VERIFIED_ACTIONS or not sig:
            raise InvalidRequestError("缺少合法的卡片回调参数")
        secret = await self._signing_secret(who.require_tenant())
        expected = sign_card_callback(secret, card_id=card_id, action=action, user_id=who.user_id or who.actor)
        if not hmac.compare_digest(sig, expected):
            raise PermissionDeniedError("卡片回调签名校验失败，已拒绝伪造确认")

        rec = await self._ctx.collections.get(who, self.manifest.plugin_id, "deliveries", card_id)
        data = dict(rec.data)
        if action == "view":
            return {"status": data.get("status"), "link": _IN_APP_LINK, "card_id": card_id}
        if data.get("status") != "sent":
            return {"status": data.get("status"), "idempotent": True, "card_id": card_id}
        data["status"] = f"acted:{action}"
        await self._ctx.collections.put(
            who, self.manifest.plugin_id, "deliveries", data, record_id=card_id, expected_version=rec.version,
        )
        # 「暂不关注」只影响提醒习惯（连续忽略 >= 3 次自动静音），不是决定
        await self._ctx.platform.butler.briefings.record_habit_ignored(
            who, str(data.get("card_kind") or "daily_brief"),
        )
        return {"status": data["status"], "idempotent": False, "card_id": card_id, "action": action}
