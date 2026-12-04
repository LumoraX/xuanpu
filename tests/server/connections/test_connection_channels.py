"""``ConnectionChannels``（N1 稿第 5.1、5.6 节）：选哪一家、每次发送先过守卫、不过闸、记最近一次成功、
授权失效标重新授权。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.guard import ConnectionGuard
from server.contexts.connections.application.oauth import OAuthFlow
from server.contexts.connections.application.outbound import ConnectionChannels, sender_key
from server.contexts.connections.domain.rules import SendPolicy
from server.kernel.connectors.outbound import (
    ChannelNotConnected,
    InviteResponse,
    OutboundMessage,
    Recipient,
    SendReceipt,
    SendRejected,
)
from server.kernel.connectors.sources import ReauthRequired
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for
from tests.server.connections.conftest import state_of

if TYPE_CHECKING:
    from server.contexts.connections.domain.models import CapabilityKind, OAuthProvider
    from server.contexts.outbound.application.ports import ChannelSenders
    from server.kernel.scope import Scope
    from tests.server.connections.conftest import World

A = scope_for("own_a")
DOCS = ConnectionDocuments()
ON = SendPolicy(active=True)
VERIFIED = SendPolicy(active=True, google_mail_send=True)
MESSAGE = OutboundMessage(to=Recipient("feishu.contact:1", "老张", "ou_zhang"), text="晚十分钟到",
                          signature="", label=OWNER_LABEL)


@dataclass
class FakePlugin:
    """记下调用的假发送插件；``fail`` 给了就抛它。"""

    channel_id: str
    calls: list[str] = field(default_factory=list)
    fail: BaseException | None = None

    def _receipt(self, what: str) -> SendReceipt:
        """记一次调用并交回回执，或抛设好的异常。"""
        self.calls.append(what)
        if self.fail is not None:
            raise self.fail
        return SendReceipt(self.channel_id, f"ext-{len(self.calls)}", "ref",
                           datetime(2026, 12, 4, tzinfo=UTC))

    async def send(self, scope: Scope, item: Any, *, idempotency_key: str) -> SendReceipt:
        """发一次。"""
        return self._receipt(f"send:{idempotency_key}")

    async def cancel(self, scope: Scope, external_id: str, *,
                     idempotency_key: str) -> SendReceipt:
        """撤回一次。"""
        return self._receipt(f"cancel:{external_id}")

    async def respond(self, scope: Scope, response: Any, *, idempotency_key: str) -> SendReceipt:
        """回一次。"""
        return self._receipt(f"respond:{response.response}")


@dataclass
class Setup:
    """接好的一套：守卫发送器、假插件、授权流程。"""

    channels: ConnectionChannels
    plugins: dict[str, FakePlugin]
    flow: OAuthFlow


def _setup(world: World, policy: SendPolicy = VERIFIED) -> Setup:
    """五个假插件、守卫与按 ``policy`` 的授权流程。"""
    plugins = {key: FakePlugin(key) for key in (
        sender_key("google", "mail_send"), sender_key("google", "calendar_invite"),
        sender_key("feishu", "mail_send"), sender_key("feishu", "message_send"),
        sender_key("feishu", "calendar_invite"))}
    guard = ConnectionGuard(storage=lambda: world.storage, tokens=world.tokens,
                            clock=world.clock)
    channels = ConnectionChannels(storage=lambda: world.storage, guard=guard,
                                  senders=dict(plugins), policy=policy)
    flow = OAuthFlow(storage=lambda: world.storage, vault=lambda: world.vault,
                     clients={"google": world.google, "feishu": world.feishu}, apps=world.apps,
                     tokens=world.tokens, clock=world.clock, attempt_ttl_seconds=300,
                     policy=VERIFIED)
    return Setup(channels, plugins, flow)


async def _connect(s: Setup, provider: OAuthProvider,
                   kinds: frozenset[CapabilityKind] | None = None) -> str:
    """连一家（可带增量能力），返回连接 id。"""
    url = await s.flow.start(A, provider, kinds, browser_hash=None)
    done = await s.flow.complete(A, provider, code="c", state=state_of(url), browser_hash=None)
    return done.connection_id


async def test_structurally_channel_senders_and_off_gives_none(world: World) -> None:
    """按结构实现 ``ChannelSenders``；段关着、没连、没开都交回 None。"""
    s = _setup(world, SendPolicy())
    senders: ChannelSenders = s.channels
    await _connect(s, "feishu", frozenset({"message_send", "mail_send"}))
    assert await senders.message_sender(A) is None
    on = _setup(world, ON).channels
    assert await on.invite_sender(A, source_id="feishu.calendar") is None  # 连了没开邀请
    assert await on.mail_sender(A, source_id="google.mail") is None  # Google 没连
    assert await _setup(world).channels.message_sender(scope_for("own_b")) is None


async def test_send_checks_guard_records_last_ok(world: World) -> None:
    """发消息：守卫通过才调插件、只调一次、记最近一次成功；不经闸门（这里根本没有闸门）。"""
    s = _setup(world)
    cid = await _connect(s, "feishu", frozenset({"message_send"}))
    world.clock.advance(120)
    sender = await s.channels.message_sender(A)
    assert sender is not None and sender.channel_id == "feishu.message_send"
    receipt = await sender.send(A, MESSAGE, idempotency_key="k1")
    assert receipt.external_id == "ext-1"
    assert s.plugins["feishu.message_send"].calls == ["send:k1"]
    found = await DOCS.connection(world.storage.documents, A, cid)
    assert found is not None and found[0].last_ok_at == world.clock.now


async def test_mail_picks_first_usable_and_respects_source(world: World) -> None:
    """发信：没给来源取先连上且开了发信的一家；给了来源只看那一家；Google 没验证的不算。"""
    s = _setup(world)
    await _connect(s, "google", frozenset({"mail_send"}))
    await _connect(s, "feishu", frozenset({"mail_send"}))
    sender = await s.channels.mail_sender(A, source_id=None)
    assert sender is not None and sender.channel_id == "google.mail_send"
    unverified = ConnectionChannels(storage=lambda: world.storage,
                                    guard=ConnectionGuard(storage=lambda: world.storage,
                                                          tokens=world.tokens,
                                                          clock=world.clock),
                                    senders=dict(s.plugins), policy=ON)
    picked = await unverified.mail_sender(A, source_id=None)
    assert picked is not None and picked.channel_id == "feishu.mail_send"
    assert await unverified.mail_sender(A, source_id="google.mail") is None
    replying = await s.channels.mail_sender(A, source_id="feishu.mail")
    assert replying is not None and replying.channel_id == "feishu.mail_send"


async def test_invites_and_responder_use_that_calendar(world: World) -> None:
    """邀请、回复用给的日历那一家；撤回也过守卫。"""
    s = _setup(world)
    await _connect(s, "google", frozenset({"calendar_invite"}))
    responder = await s.channels.invite_responder(A, source_id="google.calendar")
    assert responder is not None
    await responder.respond(A, InviteResponse("google.calendar", "ev1", "accepted",
                                              OWNER_LABEL), idempotency_key="k")
    inviter = await s.channels.invite_sender(A, source_id="google.calendar")
    assert inviter is not None
    await inviter.cancel(A, "ev1", idempotency_key="k2")
    assert s.plugins["google.calendar_invite"].calls == ["respond:accepted", "cancel:ev1"]
    assert await s.channels.invite_sender(A, source_id="feishu.calendar") is None


async def test_disabled_after_pick_is_not_connected(world: World) -> None:
    """取到发送器之后主人关了这项能力：守卫挡下，插件 0 次，抛 ChannelNotConnected。"""
    s = _setup(world)
    cid = await _connect(s, "feishu", frozenset({"message_send"}))
    sender = await s.channels.message_sender(A)
    assert sender is not None
    found = await DOCS.connection(world.storage.documents, A, cid)
    assert found is not None
    conn, version = found
    caps = tuple(replace(c, enabled=False) if c.kind == "message_send" else c
                 for c in conn.capabilities)
    async with world.storage.unit_of_work(A) as uow:
        await DOCS.put_connection(uow.documents, A, replace(conn, capabilities=caps),
                                  expected_version=version)
    with pytest.raises(ChannelNotConnected) as caught:
        await sender.send(A, MESSAGE, idempotency_key="k")
    assert caught.value.channel == "message"
    assert s.plugins["feishu.message_send"].calls == []


async def test_reauth_marks_connection_and_reports_not_connected(world: World) -> None:
    """插件说授权失效：连接标 needs_reauth，抛 ChannelNotConnected（确定没发）；再发守卫直接挡。"""
    s = _setup(world)
    cid = await _connect(s, "feishu", frozenset({"message_send"}))
    plugin = s.plugins["feishu.message_send"]
    plugin.fail = ReauthRequired(cid)
    sender = await s.channels.message_sender(A)
    assert sender is not None
    with pytest.raises(ChannelNotConnected):
        await sender.send(A, MESSAGE, idempotency_key="k")
    found = await DOCS.connection(world.storage.documents, A, cid)
    assert found is not None and found[0].status == "needs_reauth"
    with pytest.raises(ChannelNotConnected, match="重新授权"):
        await sender.send(A, MESSAGE, idempotency_key="k")
    assert len(plugin.calls) == 1


@pytest.mark.parametrize("error", [SendRejected("blocked", retryable=False), TimeoutError()])
async def test_other_errors_pass_through(world: World, error: BaseException) -> None:
    """平台拒绝与结果不明原样上抛，由处理函数分辨；不记最近一次成功。"""
    s = _setup(world)
    cid = await _connect(s, "feishu", frozenset({"message_send"}))
    world.clock.advance(120)
    s.plugins["feishu.message_send"].fail = error
    sender = await s.channels.message_sender(A)
    assert sender is not None
    with pytest.raises(type(error)):
        await sender.send(A, MESSAGE, idempotency_key="k")
    found = await DOCS.connection(world.storage.documents, A, cid)
    assert found is not None and found[0].last_ok_at != world.clock.now


async def test_plugin_missing_is_not_connected(world: World) -> None:
    """资源还没打开（映射里没有插件）：抛 ChannelNotConnected，不是悄悄交回 None。"""
    s = _setup(world)
    await _connect(s, "feishu", frozenset({"message_send"}))
    empty = ConnectionChannels(storage=lambda: world.storage,
                               guard=ConnectionGuard(storage=lambda: world.storage,
                                                     tokens=world.tokens, clock=world.clock),
                               senders={}, policy=ON)
    with pytest.raises(ChannelNotConnected):
        await empty.message_sender(A)
