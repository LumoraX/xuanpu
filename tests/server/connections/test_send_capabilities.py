"""第二版的三种发送能力（N1 稿第 5.6 节）：目录、旧文档补齐、段关着逐字同第一版、Google 发信验证（验收 #16 前半）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from server.composition import Composer, connections, gate, import_event_modules
from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.oauth import OAuthFlow
from server.contexts.connections.application.outbound import ConnectionChannels
from server.contexts.connections.application.settings import ConnectionSettings
from server.contexts.connections.domain.models import NeedsAuthorization, NeedsVerification
from server.contexts.connections.domain.rules import (
    DEFAULT_KINDS,
    SEND_KINDS,
    SendPolicy,
    capabilities_for,
)
from server.contexts.connections.forms import command_specs, query_specs
from server.contexts.outbound.application.ports import ChannelSenders
from server.kernel.commands import InMemoryCommandBus
from server.kernel.config import ServerConfig
from server.kernel.errors import InvalidRequestError
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane import InMemoryControlPlane
from tests.fakes import composition_filler
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.fakes.secrets import MemorySecretVault
from tests.plugins.connections.fake_brave import FakeBrave
from tests.plugins.connections.fake_feishu import FakeFeishu
from tests.plugins.connections.fake_google import FakeGoogle
from tests.server.connections.conftest import (
    APP_SECRETS,
    routed,
    state_of,
    v2_config,
)

if TYPE_CHECKING:
    from server.contexts.connections.domain.models import CapabilityKind, OAuthProvider
    from server.kernel.scope import Scope
    from tests.server.connections.conftest import World

A = scope_for("own_a")
DOCS = ConnectionDocuments()
ON = SendPolicy(active=True)
VERIFIED = SendPolicy(active=True, google_mail_send=True)
V1_KEYS = {"kind", "reads", "writes", "enabled", "granted"}


def _flow(world: World, policy: SendPolicy) -> OAuthFlow:
    """同一套存储与假对接上、按 ``policy`` 的授权流程。"""
    return OAuthFlow(storage=lambda: world.storage, vault=lambda: world.vault,
                     clients={"google": world.google, "feishu": world.feishu}, apps=world.apps,
                     tokens=world.tokens, clock=world.clock,
                     attempt_ttl_seconds=world.section.attempt_ttl_seconds, policy=policy)


def _settings(world: World, policy: SendPolicy) -> ConnectionSettings:
    """同一套存储上、按 ``policy`` 的设置服务。"""
    return ConnectionSettings(storage=lambda: world.storage, vault=lambda: world.vault,
                              tokens=world.tokens, clock=world.clock, policy=policy)


async def _connect(flow: OAuthFlow, scope: Scope, provider: OAuthProvider,
                   kinds: frozenset[CapabilityKind] | None = None) -> str:
    """走一遍 start 与 complete，返回连接 id。"""
    url = await flow.start(scope, provider, kinds, browser_hash=None)
    done = await flow.complete(scope, provider, code="c", state=state_of(url), browser_hash=None)
    return done.connection_id


def _caps(overview: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """总览里唯一一个连接的能力，按种类。"""
    [conn] = overview["connections"]
    return {c["kind"]: c for c in conn["capabilities"]}


def test_send_kinds_not_default_and_catalog_by_policy() -> None:
    """三种都不在默认种类；段关着目录同第一版；开着 Google 两种、飞书三种，写的范围是 others。"""
    assert all(not (SEND_KINDS & kinds) for kinds in DEFAULT_KINDS.values())
    off = SendPolicy()
    assert not {k for k, _, _ in off.catalog("feishu")} & SEND_KINDS
    assert {k for k, _, _ in ON.catalog("google")} & SEND_KINDS == {"mail_send", "calendar_invite"}
    assert {k for k, _, _ in ON.catalog("feishu")} & SEND_KINDS == SEND_KINDS
    rows = [r for r in ON.catalog("feishu") if r[0] in SEND_KINDS]
    assert all(reads is False and writes == "others" for _, reads, writes in rows)
    caps = capabilities_for("feishu", DEFAULT_KINDS["feishu"], DEFAULT_KINDS["feishu"], policy=ON)
    assert all(not c.granted and not c.enabled for c in caps if c.kind in SEND_KINDS)


async def test_off_shape_unchanged_and_send_kinds_rejected(world: World) -> None:
    """段关着：总览能力行逐字同第一版（没有发送能力、没有 needs_verification 键）；要发送能力 400。"""
    flow, settings = _flow(world, SendPolicy()), _settings(world, SendPolicy())
    await _connect(flow, A, "feishu")
    caps = _caps(await settings.overview(A))
    assert not set(caps) & SEND_KINDS
    assert all(set(row) == V1_KEYS for row in caps.values())
    with pytest.raises(InvalidRequestError):
        await flow.start(A, "feishu", frozenset({"message_send"}), browser_hash=None)


async def test_old_document_padded_when_on(world: World) -> None:
    """段关着时建的连接：开着读出补齐三种（未授权未开、能力行带 needs_verification）；增量授权后打开。"""
    cid = await _connect(_flow(world, SendPolicy()), A, "feishu")
    stored, _ = await DOCS.connection(world.storage.documents, A, cid) or (None, 0)
    assert stored is not None and not {c.kind for c in stored.capabilities} & SEND_KINDS
    settings = _settings(world, ON)
    caps = _caps(await settings.overview(A))
    for kind in SEND_KINDS:
        assert caps[kind] == {"kind": kind, "reads": False, "writes": "others", "enabled": False,
                              "granted": False, "needs_verification": False}
    with pytest.raises(NeedsAuthorization):
        await settings.set_capability(A, cid, "message_send", True)
    await _connect(_flow(world, ON), A, "feishu", frozenset({"message_send"}))
    assert "feishu:message_send" in world.feishu.last_scopes
    caps = _caps(await settings.overview(A))
    assert caps["message_send"]["enabled"] and caps["message_send"]["granted"]
    assert not caps["mail_send"]["granted"]
    assert await settings.set_capability(A, cid, "message_send", False) is True


async def test_google_mail_send_needs_verification(world: World) -> None:
    """验收 #16 前半：google_mail_send=false 时打开 Google mail_send 抛 needs_verification（400）。"""
    flow, settings = _flow(world, ON), _settings(world, ON)
    cid = await _connect(flow, A, "google")
    with pytest.raises(NeedsVerification) as caught:
        await flow.start(A, "google", frozenset({"mail_send"}), browser_hash=None)
    assert (caught.value.code, caught.value.status) == ("needs_verification", 400)
    with pytest.raises(NeedsVerification):
        await settings.set_capability(A, cid, "mail_send", True)
    caps = _caps(await settings.overview(A))
    assert caps["mail_send"]["needs_verification"] is True
    assert caps["calendar_invite"]["needs_verification"] is False
    # 邀请不受验证限制；验证通过后发信也能授权
    await _connect(flow, A, "google", frozenset({"calendar_invite"}))
    await _connect(_flow(world, VERIFIED), A, "google", frozenset({"mail_send"}))
    caps = _caps(await _settings(world, VERIFIED).overview(A))
    assert caps["mail_send"]["enabled"] and caps["mail_send"]["needs_verification"] is False


async def test_commands_accept_send_kinds_only_when_on(world: World) -> None:
    """命令入参：段开着收三种发送能力、Google 发信抛 needs_verification；关着入参同第一版、不收。"""
    for policy, sending in ((ON, True), (SendPolicy(), False)):
        bus = InMemoryCommandBus(TableGate(FakeBudget()))
        settings = _settings(world, policy)
        flow = _flow(world, policy)
        undo = FakeUndo(world.clock, bus)  # type: ignore[arg-type]
        for spec in command_specs(flow=lambda f=flow: f, settings=lambda s=settings: s,  # type: ignore[misc]
                                  undo=lambda u=undo: u, sending=sending):  # type: ignore[misc]
            bus.register(spec)
        for query in query_specs(settings=lambda s=settings: s):  # type: ignore[misc]
            bus.register_query(query)
        payload = {"provider": "google", "capabilities": ["mail_send"]}
        if sending:
            with pytest.raises(NeedsVerification):
                await bus.dispatch(A, "connections.connect", payload)
            started = await bus.dispatch(A, "connections.connect",
                                         {"provider": "feishu", "capabilities": ["mail_send"]})
            assert started.ok
        else:
            refused = await bus.dispatch(A, "connections.connect", payload)
            assert not refused.ok and refused.decision_id is None


# ---- 经 HTTP：第二版对外段开着时 /v2/connections 的能力行与 needs_verification ----


def _v2_composer(transport: httpx.AsyncBaseTransport | None, *, on: bool = True) -> Composer:
    """第二版（含对外段）显式开或关（不受测试开关改默认值的影响）：真闸门 + 本线 + 补齐的假端口。"""
    base = v2_config()
    cfg = ServerConfig.model_validate({
        **base.model_dump(mode="json"), "v2": {"enabled": on}, "v3": {"enabled": False},
    })
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2)
    import_event_modules()
    gate.compose(composer)
    connections.compose(composer, transport=transport)
    composition_filler.compose(composer)
    composer.finish()
    return composer


async def test_http_v2_rows_and_needs_verification(world_opener: Any,
                                                   local_sandboxes: Any) -> None:
    """段开着：能力行多三种发送能力与 needs_verification；要 Google 发信 400 needs_verification；
    组合根交出 ChannelSenders。"""
    opened = await world_opener(store=InMemoryControlPlane(), sandboxes=local_sandboxes())
    try:
        google, feishu, brave = FakeGoogle(), FakeFeishu(), FakeBrave()
        composer = _v2_composer(routed(google, feishu, brave))
        assert isinstance(composer.port(ChannelSenders), ConnectionChannels)
        assert ChannelSenders not in _v2_composer(None, on=False).ports()  # 第二版关着不交出
        vault = MemorySecretVault()
        for name, value in APP_SECRETS.items():
            await vault.put("platform", name, value, actor="test")
        composer.provide_platform(SecretVault, vault)
        app = create_app(opened.platform, composer=composer)
        headers = {"X-Test-Owner": "own_a"}
        async with composer.run(), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://xuanpu") as http:
            started = await http.post("/v2/connections/google/start", headers=headers)
            back = await http.get("/v2/connections/google/callback", headers=headers, params={
                "code": "code-google-own_a-zq8",
                "state": state_of(started.json()["data"]["authorize_url"])})
            assert back.status_code == 303
            listing = (await http.get("/v2/connections", headers=headers)).json()
            caps = _caps(listing)
            assert set(caps) & SEND_KINDS == {"mail_send", "calendar_invite"}
            assert caps["mail_send"]["needs_verification"] is True
            assert caps["calendar"]["needs_verification"] is False
            refused = await http.post("/v2/connections/google/start", headers=headers,
                                      json={"capabilities": ["mail_send"]})
            assert refused.status_code == 400
            assert refused.json()["error"]["code"] == "needs_verification"
            # 资源打开时造好了发送插件：打开邀请后取得到守卫过的发邀请器
            channels = composer.port(ChannelSenders)
            assert await channels.invite_sender(A, source_id="google.calendar") is None
            more = await http.post("/v2/connections/google/start", headers=headers,
                                   json={"capabilities": ["calendar_invite"]})
            assert (await http.get("/v2/connections/google/callback", headers=headers, params={
                "code": "code-google-own_a-zq9",
                "state": state_of(more.json()["data"]["authorize_url"])})).status_code == 303
            inviter = await channels.invite_sender(A, source_id="google.calendar")
            assert inviter is not None and inviter.channel_id == "google.calendar_invite"
    finally:
        await opened.platform.close()
