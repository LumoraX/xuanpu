"""对外目录接真的连接侧发送器与飞书插件（N1 验收 #10、#16 后半）：

- 只连 Google 时 ``directory.mail()`` 抛 ``ChannelNotConnected``（Google 发信要等验证）；
- 只连飞书且开了 ``mail_send``：发信走 ``…/user_mailboxes/me/messages/send``；
- 记账：同一幂等键调两次，对方只收到 1 个请求、两次回执相同；第一次超时后第二次抛
  ``uncertain_previous``、请求 0 个。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from plugins.connections._common.grants import Grant
from plugins.connections._common.http import make_client
from plugins.connections.feishu.client import FEISHU_HOSTS
from plugins.connections.feishu.send import FeishuMailSender
from server.contexts.connections.application.guard import ConnectionGuard
from server.contexts.connections.application.oauth import OAuthFlow
from server.contexts.connections.application.outbound import ConnectionChannels, sender_key
from server.contexts.connections.domain.rules import SendPolicy
from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
from server.kernel.connectors.outbound import (
    ChannelNotConnected,
    OutboundMail,
    Recipient,
    SendRejected,
)
from server.kernel.scope import OWNER_LABEL
from tests.fakes.memory import FakeMemory
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeSourceDirectory
from tests.server.connections.conftest import state_of

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.connections.domain.models import CapabilityKind, OAuthProvider
    from server.kernel.scope import Scope
    from tests.server.connections.conftest import World

A = scope_for("own_a")
NOW = datetime(2026, 12, 4, 9, tzinfo=UTC)
ON = SendPolicy(active=True)
MAIL = OutboundMail(to=(Recipient("ent_1", "老张", "zhang@example.com"),), subject="周四",
                    body="周四见。", signature="", label=OWNER_LABEL)


async def _grants(scope: Scope, *, refresh: bool = False) -> Grant:
    """固定的一份飞书用户授权。"""
    return Grant(connection_id="con_f", access_token="user-token", owner_ids=("ou_me",),
                 account="me@corp.com")


class Feishu:
    """假飞书：记下请求，按给的处理函数回答。"""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        """记下处理函数。"""
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """记一次再回答。"""
        self.requests.append(request)
        return self.handler(request)


def _ok(request: httpx.Request) -> httpx.Response:
    """发信成功。"""
    return httpx.Response(200, json={"code": 0, "msg": "ok", "data": {"message_id": "m_1"}})


def _timeout(request: httpx.Request) -> httpx.Response:
    """读超时：可能已发出。"""
    raise httpx.ReadTimeout("timed out", request=request)


async def _directory(world: World, http: httpx.AsyncClient) -> LedgerOutboundDirectory:
    """真目录 ← 真 ``ConnectionChannels`` ← 真飞书发信插件。"""
    guard = ConnectionGuard(storage=lambda: world.storage, tokens=world.tokens,
                            clock=world.clock)
    plugins: dict[str, Any] = {
        sender_key("feishu", "mail_send"): FeishuMailSender(http, _grants, clock=lambda: NOW)}
    channels = ConnectionChannels(storage=lambda: world.storage, guard=guard, senders=plugins,
                                  policy=ON)
    memory = FakeMemory(world.storage, clock=world.clock)
    return LedgerOutboundDirectory(senders=lambda: channels, sources=FakeSourceDirectory,
                                   memory=lambda: memory, storage=lambda: world.storage,
                                   clock=world.clock)


async def _connect(world: World, provider: OAuthProvider,
                   kinds: frozenset[CapabilityKind]) -> None:
    """连一家并打开这些增量能力。"""
    flow = OAuthFlow(storage=lambda: world.storage, vault=lambda: world.vault,
                     clients={"google": world.google, "feishu": world.feishu}, apps=world.apps,
                     tokens=world.tokens, clock=world.clock, attempt_ttl_seconds=300, policy=ON)
    url = await flow.start(A, provider, kinds, browser_hash=None)
    await flow.complete(A, provider, code="c", state=state_of(url), browser_hash=None)


async def test_only_google_mail_not_connected(world: World) -> None:
    """验收 #16 后半（一）：只连 Google（发信等验证）时取发信器抛 ``ChannelNotConnected``。"""
    await _connect(world, "google", frozenset({"calendar", "mail"}))
    async with make_client(FEISHU_HOSTS, timeout=5,
                           transport=httpx.MockTransport(_ok)) as http:
        directory = await _directory(world, http)
        with pytest.raises(ChannelNotConnected) as e:
            await directory.mail(A)
    assert e.value.channel == "mail"


async def test_feishu_mail_path_and_same_key_once(world: World) -> None:
    """验收 #16 后半（二）与 #10 前半：走飞书邮箱；同一幂等键两次只发 1 个请求、回执相同。"""
    await _connect(world, "feishu", frozenset({"mail_send"}))
    feishu = Feishu(_ok)
    async with make_client(FEISHU_HOSTS, timeout=5,
                           transport=httpx.MockTransport(feishu)) as http:
        directory = await _directory(world, http)
        r1 = await (await directory.mail(A)).send(A, MAIL, idempotency_key="k1")
        r2 = await (await directory.mail(A)).send(A, MAIL, idempotency_key="k1")
    assert r1 == r2
    [req] = feishu.requests
    assert req.url.path == "/open-apis/mail/v1/user_mailboxes/me/messages/send"


async def test_timeout_then_uncertain_previous(world: World) -> None:
    """验收 #10 后半：第一次超时（结果不明），第二次抛 ``uncertain_previous``、请求 0 个。"""
    await _connect(world, "feishu", frozenset({"mail_send"}))
    feishu = Feishu(_timeout)
    async with make_client(FEISHU_HOSTS, timeout=5,
                           transport=httpx.MockTransport(feishu)) as http:
        directory = await _directory(world, http)
        with pytest.raises(Exception) as first:
            await (await directory.mail(A)).send(A, MAIL, idempotency_key="k1")
        assert not isinstance(first.value, SendRejected)
        sent_before = len(feishu.requests)
        with pytest.raises(SendRejected) as second:
            await (await directory.mail(A)).send(A, MAIL, idempotency_key="k1")
    assert second.value.reject_code == "uncertain_previous"
    assert len(feishu.requests) == sent_before
