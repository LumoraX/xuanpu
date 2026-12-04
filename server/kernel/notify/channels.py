"""离开页面的渠道：把一批通知成文、找到收件处、发出去（邮件或发到主人自己的飞书）。

只管「怎么发」；过闸、投递记录、重试与留痕在 ``delivery.py``。失败一律抛 ``DeliveryError``
（短错误码），任何别的异常由投递处理器按「结果不明」处理。

第二版推送（N6）：``web_push`` 只在构造时给了 ``push`` 才认；它一次要发给几台、逐台记结果，所以
不走 ``send``，由投递处理器直接调 ``WebPush.attempt``，这里只给就绪检查与闸门的动作名和一句话。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from server.kernel.connectors.sources import ReauthRequired, SourceWriteFailed
from server.kernel.notify.email import DeliveryError, compose_mail, message_id

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.connectors.sources import SelfMessenger, SourceDirectory
    from server.kernel.notify.email import EmailTransport
    from server.kernel.notify.push.service import WebPush
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope

ACTIONS = {"email": "notify.send_email", "self_message": "notify.send_self_message",
           "web_push": "notify.send_web_push"}
"""交给闸门的动作名。"""
SUMMARIES = {"email": "把通知发到你自己的邮箱", "self_message": "把通知发到你自己的飞书",
             "web_push": "把通知推到你自己的浏览器"}
"""交给闸门的一句话（不含通知原文）。"""


class Channels:
    """按渠道发一批通知。"""

    def __init__(self, *, profiles: OwnerProfiles, transport: EmailTransport | None,
                 from_address: str | None, sources: SourceDirectory | None,
                 public_base_url: str, push: WebPush | None = None) -> None:
        """注入主人资料、邮件传输（没配为空）、来源目录（没有为空）、回到玄圃的链接与推送（第二版）。"""
        self._profiles = profiles
        self._transport = transport
        self._from = from_address
        self._sources = sources
        self._link = public_base_url
        self.push = push

    async def ready(self, scope: Scope, channel: str,
                    delivery: Mapping[str, Any] | None = None) -> str | None:
        """这个渠道现在能不能发：能发返回 None，不能返回错误码。``delivery`` 是投递记录（推送要看）。"""
        if channel == "web_push":
            if self.push is None:
                return "not_configured"
            return await self.push.ready(scope, delivery or {})
        if channel == "email":
            if self._transport is None or self._from is None:
                return "not_configured"
            if not (await self._profiles.profile(scope)).email:
                return "no_address"
            return None
        if self._sources is None or not await self._sources.sources(scope, "self_message"):
            return "not_connected"
        return None

    async def send(self, scope: Scope, channel: str, delivery_id: str,
                   items: Sequence[dict[str, Any]]) -> str:
        """发出去，返回回执（邮件是 ``Message-ID``，飞书是消息号）；失败抛 ``DeliveryError``。"""
        profile = await self._profiles.profile(scope)
        subject, text = compose_mail(locale=profile.locale,
                                     items=[(i["title"], i["body"]) for i in items],
                                     link=self._link)
        if channel == "email":
            return await self._email(profile.email, delivery_id, subject, text)
        return await self._self_message(scope, f"{subject}\n\n{text}")

    async def _email(self, to: str | None, delivery_id: str, subject: str, text: str) -> str:
        """经邮件传输发给主人自己。"""
        if self._transport is None or self._from is None:
            raise DeliveryError("not_configured", retryable=False)
        if not to:
            raise DeliveryError("no_address", retryable=False)
        mid = message_id(delivery_id, self._from)
        await self._transport.send(to=to, subject=subject, text=text, message_id=mid)
        return mid

    async def _self_message(self, scope: Scope, text: str) -> str:
        """经主人连的「发给自己」来源（飞书）发；来源的错误归成短码。"""
        if self._sources is None:
            raise DeliveryError("not_connected", retryable=False)
        ids = await self._sources.sources(scope, "self_message")
        if not ids:
            raise DeliveryError("not_connected", retryable=False)
        messenger = cast("SelfMessenger", self._sources.get(ids[0]))
        try:
            return await messenger.send_to_self(scope, text)
        except SourceWriteFailed as exc:
            raise DeliveryError("send_failed", retryable=exc.retryable) from exc
        except ReauthRequired as exc:
            raise DeliveryError("reauth", retryable=False) from exc


__all__ = ["ACTIONS", "SUMMARIES", "Channels"]
