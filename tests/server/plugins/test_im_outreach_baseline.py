"""L14 第 9 条：IM 外推不接拍板，签名密钥进保管库，没配发送器不挂载（设计稿第 5.8 节，验收 10）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.config_sections.baseline import BaselineSection
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.tenancy import Principal
from server.kernel.plugins.builtin.channel_plugins import (
    SIGNING_SECRET_NAME,
    DryRunChannelTransport,
    ImOutreachChannelPlugin,
)
from server.kernel.plugins.builtin_registry import purge_legacy_signing_key

if TYPE_CHECKING:
    from pathlib import Path

    from server.kernel.secrets import SecretVault

PLUGIN = "im-outreach"


class _SlowVault:
    """把取、写都拖慢一拍的保管库包装，让两次并发派发真正交错，并数写入次数。"""

    def __init__(self, inner: SecretVault) -> None:
        """包住真实保管库。"""
        self._inner = inner
        self.puts: list[tuple[str, str]] = []

    async def put(self, tenant_id: str, name: str, value: str, *, actor: str) -> None:
        """先让出控制权再写入，并记下写了哪把。"""
        await asyncio.sleep(0.01)
        self.puts.append((tenant_id, name))
        await self._inner.put(tenant_id, name, value, actor=actor)

    async def get(self, tenant_id: str, name: str) -> str:
        """先让出控制权再取。"""
        await asyncio.sleep(0.01)
        return await self._inner.get(tenant_id, name)

    async def names(self, tenant_id: str) -> list[str]:
        """原样转发。"""
        return await self._inner.names(tenant_id)

    async def delete(self, tenant_id: str, name: str) -> bool:
        """原样转发。"""
        return await self._inner.delete(tenant_id, name)


async def _member(world: Any, user_id: str) -> Principal:
    """在 acme 里建一名员工，返回代他调用的身份。"""
    await world.platform.identity.store.create_user(
        UserRecord(
            user_id=user_id, tenant_id="acme", role="tenant_member", status="active",
            display_name=user_id, created_at=1000.0,
        )
    )
    return Principal(role="tenant_member", tenant_id="acme", user_id=user_id, key_id=None)


class _EchoTransport(DryRunChannelTransport):
    """像开放平台那样把整张卡片回显在回执里，并记下发出的每张卡。"""

    def __init__(self) -> None:
        """初始化发出记录。"""
        self.sent: list[dict[str, Any]] = []

    async def send_card(self, channel: Any, target_id: str, card_payload: dict[str, Any]) -> dict[str, Any]:
        """记下卡片，回执里带上 ``message_id`` 与整张卡片的回显。"""
        self.sent.append(card_payload)
        receipt = await super().send_card(channel, target_id, card_payload)
        return {**receipt, "message_id": f"om_{len(self.sent)}", "card": card_payload}


def _view_signature(card: dict[str, Any]) -> str:
    """从发出的飞书卡片里取「查看」按钮的签名。"""
    buttons = card["body"]["elements"][-1]["actions"]
    view = next(b for b in buttons if b["value"]["action"] == "view")
    return str(view["value"]["signature"])


async def _mount_with_dry_run(
    world: Any, who: Principal, transport: DryRunChannelTransport | None = None,
) -> None:
    """手动登记带测试发送器的插件、挂载，并给员工绑定飞书通道。"""
    world.platform.plugins.register(
        ImOutreachChannelPlugin(transport=transport or DryRunChannelTransport())
    )
    await world.platform.plugins.mount(PLUGIN)
    await world.platform.plugins.dispatch_http(
        PLUGIN, "PUT", "binding", who, {"channel": "feishu", "target_id": "ou_x", "enabled": True},
    )


async def _dispatch_approval(world: Any, who: Principal) -> dict[str, Any]:
    """派发一张拍板卡。"""
    result: dict[str, Any] = await world.platform.plugins.dispatch_http(
        PLUGIN, "POST", "dispatch", who,
        {"card_kind": "approval_card", "title": "请拍板", "body": "对外发送报价单。"},
    )
    return result


async def test_plugin_refuses_mount_without_transport(world: Any) -> None:
    """没配发送器的 IM 外推拒绝挂载，并说明原因。"""
    world.platform.plugins.register(ImOutreachChannelPlugin())
    with pytest.raises(ConflictError, match="发送器"):
        await world.platform.plugins.mount(PLUGIN)
    assert world.platform.plugins.record(PLUGIN).state == "failed"


async def test_platform_with_im_outreach_on_but_no_transport_fails_start(
    world: Any, tmp_path: Path,
) -> None:
    """打开 IM 外推却不配发送器，平台启动失败。"""
    sibling = world.sibling(
        "inst-im", data_dir=tmp_path / "im",
        baseline=BaselineSection(builtin_plugins={PLUGIN: True}),
    )
    try:
        with pytest.raises(ConflictError, match="发送器"):
            await sibling.start()
    finally:
        await sibling.close()


async def test_signing_key_in_vault_and_legacy_file_removed(world: Any) -> None:
    """签名密钥按租户存进保管库；旧的密钥文件在登记内置插件时被删掉。"""
    legacy = world.data_dir / "secrets" / "im_outreach_hmac.key"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("old-process-wide-secret", encoding="utf-8")

    who = await _member(world, "usr_vault")
    await _mount_with_dry_run(world, who)
    await _dispatch_approval(world, who)
    assert SIGNING_SECRET_NAME == "im-outreach-hmac"
    assert SIGNING_SECRET_NAME in await world.platform.vault.names("acme")
    # 插件不读旧文件：保管库里的密钥是新生成的
    assert await world.platform.vault.get("acme", SIGNING_SECRET_NAME) != "old-process-wide-secret"

    assert purge_legacy_signing_key(world.data_dir) is True
    assert not legacy.exists()
    assert purge_legacy_signing_key(world.data_dir) is False


async def test_register_builtin_plugins_purges_legacy_file_even_when_off(
    world: Any, tmp_path: Path,
) -> None:
    """IM 外推关着时，平台登记内置插件也会删掉旧密钥文件。"""
    data_dir = tmp_path / "legacy"
    legacy = data_dir / "secrets" / "im_outreach_hmac.key"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("old", encoding="utf-8")
    sibling = world.sibling("inst-legacy", data_dir=data_dir)
    try:
        assert not legacy.exists()
        assert PLUGIN not in {r.plugin_id for r in sibling.plugins.list_plugins()}
    finally:
        await sibling.close()


async def test_dispatch_response_has_no_signature(world: Any) -> None:
    """拍板卡只给「在玄圃里查看」一个按钮，响应里不带卡片负载与任何签名。"""
    who = await _member(world, "usr_nosig")
    await _mount_with_dry_run(world, who)
    sent = await _dispatch_approval(world, who)
    assert set(sent) <= {"delivered", "card_id", "channel", "receipt", "actions"}
    assert sent["actions"] == [{"action": "view", "label": "在玄圃里查看"}]
    assert "signature" not in str(sent)

    brief = await world.platform.plugins.dispatch_http(
        PLUGIN, "POST", "dispatch", who,
        {"card_kind": "daily_brief", "title": "今日要点", "body": "九点评审会。"},
    )
    assert brief["actions"] == [{"action": "ignore", "label": "暂不关注"}]


async def test_callback_approve_refused_and_record_unchanged(world: Any) -> None:
    """IM 里点批准、驳回都被拒，指回玄圃；投递记录不变。"""
    who = await _member(world, "usr_refuse")
    await _mount_with_dry_run(world, who)
    sent = await _dispatch_approval(world, who)
    collections = world.platform.plugins.collections
    before = await collections.get(who, PLUGIN, "deliveries", sent["card_id"])

    for action in ("approve", "reject"):
        cb = await world.platform.plugins.dispatch_http(
            PLUGIN, "POST", "card-callback", who,
            {"card_id": sent["card_id"], "action": action, "signature": "0" * 64},
        )
        assert cb == {
            "status": "refused", "message": "请在玄圃里拍板", "link": "/", "card_id": sent["card_id"],
        }
    after = await collections.get(who, PLUGIN, "deliveries", sent["card_id"])
    assert after.data["status"] == "sent"
    assert after.version == before.version

    with pytest.raises(InvalidRequestError):
        await world.platform.plugins.dispatch_http(
            PLUGIN, "POST", "card-callback", who,
            {"card_id": sent["card_id"], "action": "escalate", "signature": "0" * 64},
        )


async def test_signing_key_created_once_under_concurrency(world: Any, monkeypatch: Any) -> None:
    """同一租户两次并发派发只生成一把密钥；两张真发出去的卡片上的「查看」签名都能验过，且不改记录。"""
    slow = _SlowVault(world.platform.vault)
    monkeypatch.setattr(world.platform, "vault", slow)
    who = await _member(world, "usr_race")
    echo = _EchoTransport()
    await _mount_with_dry_run(world, who, echo)

    first, second = await asyncio.gather(
        _dispatch_approval(world, who), _dispatch_approval(world, who),
    )
    assert slow.puts == [("acme", SIGNING_SECRET_NAME)]
    sent_by_id = {card["meta"]["card_id"]: card for card in echo.sent}
    collections = world.platform.plugins.collections
    for card in (first, second):
        before = await collections.get(who, PLUGIN, "deliveries", card["card_id"])
        sig = _view_signature(sent_by_id[card["card_id"]])
        cb = await world.platform.plugins.dispatch_http(
            PLUGIN, "POST", "card-callback", who,
            {"card_id": card["card_id"], "action": "view", "signature": sig},
        )
        # 「查看」只回记录现状与跳转链接，不改记录
        assert cb == {"status": "sent", "link": "/", "card_id": card["card_id"]}
        after = await collections.get(who, PLUGIN, "deliveries", card["card_id"])
        assert after.version == before.version


async def test_echoed_card_in_receipt_is_dropped(world: Any) -> None:
    """开放平台把整张卡片回显在回执里时，投递记录与派发响应都只留白名单字段，签名不外泄。"""
    who = await _member(world, "usr_echo")
    await _mount_with_dry_run(world, who, _EchoTransport())
    sent = await _dispatch_approval(world, who)
    assert sent["receipt"]["message_id"] == "om_1"
    assert "card" not in sent["receipt"]
    stored = await world.platform.plugins.collections.get(who, PLUGIN, "deliveries", sent["card_id"])
    assert "card" not in stored.data["receipt"]
    assert "signature" not in str(sent) and "signature" not in str(stored.data)


async def test_signing_secret_name_reserved_for_tenant_api(world: Any) -> None:
    """租户管理员不能经密钥接口写或删 IM 签名密钥：改了它就能伪造「暂不关注」回调。"""
    from server.kernel.errors import PermissionDeniedError
    from server.kernel.plugins.builtin_registry import RESERVED_SECRET_NAMES

    assert SIGNING_SECRET_NAME in RESERVED_SECRET_NAMES
    with pytest.raises(PermissionDeniedError, match="由平台自管"):
        await world.platform.put_secret(world.admin, SIGNING_SECRET_NAME, "attacker-chosen")
    with pytest.raises(PermissionDeniedError, match="由平台自管"):
        await world.platform.delete_secret(world.admin, SIGNING_SECRET_NAME)
    assert SIGNING_SECRET_NAME not in await world.platform.vault.names("acme")
