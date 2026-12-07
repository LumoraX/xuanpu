"""O1 SSRF 防护、命令表单与 R1 注入拦截、开关关闭 404 及双实例跨机 HTTP 端到端测试。"""

from __future__ import annotations

import base64
import json
from contextlib import AsyncExitStack
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from ulid import ULID

from server.api.v2 import mount as mount_v2
from server.composition import Composer, compose_all
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.config import ServerConfig
from server.kernel.errors import PermissionDeniedError, PlatformError
from server.kernel.federation import wire
from server.kernel.federation.commands import FederationCommands, command_specs, query_specs
from server.kernel.federation.identity_service import VaultFederationIdentity
from server.kernel.federation.inbox import VerifiedInbox
from server.kernel.federation.membership import DocumentMembershipRegistry
from server.kernel.federation.outbox import ReliableOutbox
from server.kernel.federation.ports import (
    FederationEnvelope,
    FederationIdentity,
    FederationInbox,
    FederationOutbox,
    MembershipRegistry,
)
from server.kernel.federation.store import FederationEndpointRefused
from server.kernel.federation.transport import (
    HttpsTransport,
    LoopbackTransport,
    RouterTransport,
    check_federation_endpoint,
)
from server.kernel.gate.ports import Gate, Origin
from server.kernel.gate.seal import SealKey
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import (
    EXTERNAL_LABEL,
    OWNER_LABEL,
    Actor,
    OrgAdminVerifier,
    OwnerId,
    ScopeIssuer,
)
from server.kernel.secrets import SecretVault
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.models import FakeBudget
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeOrgAdminVerifier, FakeScopeIssuer, scope_for
from tests.fakes.secrets import MemorySecretVault

KEY = base64.b64encode(b"k" * 32).decode()
T0 = datetime(2026, 12, 7, 11, 0, tzinfo=UTC)


def _make_v2_app(composer: Composer) -> FastAPI:
    """用组合根挂上 ``/v2`` 全部路由与标准平台错误信封处理器。"""
    app = FastAPI()

    @app.exception_handler(PlatformError)
    async def _on_platform_error(_request: Request, exc: PlatformError) -> JSONResponse:
        """按平台统一错误信封返回状态码与错误码。"""
        return JSONResponse(
            {"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status,
        )

    mount_v2(app, composer)
    return app


class _FixedClock:
    """满足 ``WallClock`` 的可控时钟。"""

    def __init__(self, start: datetime = T0) -> None:
        """从 ``start`` 开始。"""
        self._now = start

    def now(self) -> datetime:
        """返回当前时间。"""
        return self._now

    def __call__(self) -> datetime:
        """作为 ``WallClock`` 被直接调用。"""
        return self._now


# ---- 1. SSRF 防护测试 ----


@pytest.mark.parametrize("url", [
    "https://169.254.169.254/v2/federation/inbox",
    "https://10.0.0.1/v2/federation/inbox",
    "https://192.168.1.5/v2/federation/inbox",
    "https://172.16.0.9/v2/federation/inbox",
    "https://100.100.100.200/v2/federation/inbox",
    "https://127.0.0.1/v2/federation/inbox",
    "https://[::1]/v2/federation/inbox",
    "https://[fe80::1]/v2/federation/inbox",
    "https://[fd00:ec2::254]/v2/federation/inbox",
    "https://localhost/v2/federation/inbox",
    "https://metadata.google.internal/v2/federation/inbox",
    "https://intranet/v2/federation/inbox",
    "http://example.com/v2/federation/inbox",
    "ftp://example.com/v2/federation/inbox",
    "https://user:pass@example.com/v2/federation/inbox",
])
async def test_ssrf_blocks_private_and_invalid_endpoints(url: str) -> None:
    """所有私网、回环、链路本地、云元数据与非 https 地址均被拒绝。"""
    with pytest.raises(FederationEndpointRefused):
        await check_federation_endpoint(url, allow_http_loopback_only=True)


async def test_ssrf_blocks_dns_resolving_to_private_ip_and_loopback_flag() -> None:
    """域名 DNS 解析到 ``10.0.0.1`` / IPv6 链路本地 / IPv4 映射私网时拒连；明文回环受开关控制。"""
    for bad_ip in ("10.0.0.1", "169.254.169.254", "fe80::1", "::ffff:10.0.0.1"):
        async def _bad_dns(_host: str, _port: int, ip: str = bad_ip) -> list[str]:
            """模拟 DNS 重绑定返回私网 IP。"""
            return [ip]

        with pytest.raises(FederationEndpointRefused):
            await check_federation_endpoint(
                "https://peer.example.com/v2/federation/inbox",
                allow_http_loopback_only=True,
                resolver=_bad_dns,
            )

    # 公网解析结果放行
    async def _public_dns(_host: str, _port: int) -> list[str]:
        """模拟正常公网 IP。"""
        return ["93.184.216.34"]

    parts = await check_federation_endpoint(
        "https://peer.example.com/v2/federation/inbox",
        allow_http_loopback_only=False,
        resolver=_public_dns,
    )
    assert parts.hostname == "peer.example.com"

    # allow_http_loopback_only=False 时连 http://127.0.0.1:<port> 也拒
    with pytest.raises(FederationEndpointRefused):
        await check_federation_endpoint(
            "http://127.0.0.1:18081/v2/federation/inbox",
            allow_http_loopback_only=False,
        )
    parts_lb = await check_federation_endpoint(
        "http://127.0.0.1:18081/v2/federation/inbox",
        allow_http_loopback_only=True,
    )
    assert parts_lb.port == 18081


async def test_https_transport_refuses_redirects() -> None:
    """远端返回 302 跳转云元数据地址时拒绝跟随，抛 ``FederationEndpointRefused``。"""
    def _redirect_handler(_request: httpx.Request) -> httpx.Response:
        """返回指向 AWS 元数据的 302 重定向。"""
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})

    transport = HttpsTransport(
        allow_http_loopback_only=True,
        http_transport=httpx.MockTransport(_redirect_handler),
    )
    key = wire.generate_private_key()
    pub = wire.public_key_of(key)
    env = FederationEnvelope(
        envelope_id=f"fenv_{ULID()}",
        binding_id=wire.BindingId("bnd_1"),
        sender_key=pub,
        recipient_key=pub,
        topic="receipt.ack",
        payload={"ref": "fenv_0"},
        sent_at=T0,
        nonce="aa" * 16,
        signature="sig",
    )
    try:
        with pytest.raises(FederationEndpointRefused):
            await transport.deliver("http://127.0.0.1:18099/v2/federation/inbox", env)
    finally:
        await transport.aclose()


# ---- 2. 命令、表单、owner_actor 自查与 R1 外来注入拦截 ----


async def test_commands_forms_owner_actor_and_r1_external_rejection() -> None:
    """三条命令双语表单齐备，非主人调抛 403，染外来内容调 ``federation.accept_invite`` 被 R1 拒。"""
    clock = _FixedClock()
    storage = MemoryStorage(clock=clock.now)
    vault = MemorySecretVault()
    profiles = FakeOwnerProfiles()
    profiles.set("own_a", display_name="甲", kind="person")
    profiles.set("own_o", display_name="某组织", kind="organization")
    admins = FakeOrgAdminVerifier()
    admins.grant("own_a", "own_o", display_name="某组织")
    issuer = FakeScopeIssuer(organizations={"own_o"}, org_admins=admins)

    identity = VaultFederationIdentity(
        storage=lambda: storage, vault=lambda: vault, profiles=lambda: profiles, issuer=lambda: issuer,
    )
    inbox = VerifiedInbox(
        storage=lambda: storage, identity=lambda: identity, issuer=lambda: issuer, clock=clock.now,
    )
    outbox = ReliableOutbox(
        storage=lambda: storage,
        identity=lambda: identity,
        transport=lambda: LoopbackTransport(inbox.receive_raw),
        issuer=lambda: issuer,
        clock=clock.now,
    )
    registry = DocumentMembershipRegistry(
        storage=lambda: storage,
        identity=lambda: identity,
        outbox=lambda: outbox,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        clock=clock.now,
    )
    seal_key = SealKey()
    gate = GovernedGate(
        storage=lambda: storage,
        budget=FakeBudget,
        clock=clock.now,
        table="v3",
        seal_key=seal_key,
        profiles=lambda: profiles,
    )
    bus = InMemoryCommandBus(
        gate,
        deferred=DocumentDeferredStore(storage, clock=clock.now),
        clock=clock,
        seal_key=seal_key,
        v2=True,
        v3=True,
    )
    cmds = FederationCommands(lambda: registry)
    for spec in command_specs(cmds):
        bus.register(spec)
    for q in query_specs(cmds):
        bus.register_query(q)

    # 双语表单检查
    for locale in ("zh", "en"):
        forms = {f.command: f for f in bus.forms(locale)}
        assert {"federation.issue_invite", "federation.accept_invite", "federation.leave"} <= set(forms)
        for name in ("federation.issue_invite", "federation.accept_invite", "federation.leave"):
            assert forms[name].section == "connections"
            assert forms[name].title

    # 组织管理员签发邀请成功
    org_scope = await issuer.org_admin(OwnerId("own_a"), OwnerId("own_o"))
    issued = await bus.dispatch(org_scope, "federation.issue_invite", {"ttl_hours": 24})
    assert issued.ok is True
    invite_json = issued.data["invite_json"]

    # 管家调用：带干净标签放过 R1/R3 后被处理函数的 owner_actor 自查拒绝（403）
    butler_scope = scope_for("own_a").as_actor(Actor("butler", "butler"))
    with pytest.raises(PermissionDeniedError):
        await bus.dispatch(
            butler_scope,
            "federation.accept_invite",
            {"invite_json": invite_json},
            labels=(OWNER_LABEL,),
            origin=Origin.BUTLER_DRAFTED,
        )

    # 染外来内容的一轮尝试调 federation.accept_invite 被 R1 硬拒！
    person_scope = await issuer.owner(OwnerId("own_a"))
    tainted_res = await bus.dispatch(
        person_scope,
        "federation.accept_invite",
        {"invite_json": invite_json},
        labels=(EXTERNAL_LABEL,),
    )
    assert tainted_res.ok is False
    assert tainted_res.decision_id is not None
    assert await registry.list_bindings(person_scope, state="all") == []

    # 干净主人调用成功，并可查询与退出
    ok_res = await bus.dispatch(
        person_scope, "federation.accept_invite", {"invite_json": invite_json},
    )
    assert ok_res.ok is True
    binding_id = ok_res.data["binding"]["binding_id"]
    queried = await bus.query(person_scope, "federation.bindings", {"state": "active"})
    assert [b["binding_id"] for b in queried["bindings"]] == [binding_id]
    left_res = await bus.dispatch(
        person_scope, "federation.leave", {"binding_id": binding_id, "reason": "完成测试"},
    )
    assert left_res.ok is True
    assert left_res.data["binding"]["state"] == "exited"


# ---- 3. 开关关闭时 /v2/federation/* 全 404 ----


@pytest.mark.parametrize("v3_enabled,seg_enabled", [(False, True), (True, False)])
async def test_routes_return_404_when_federation_disabled(
    v3_enabled: bool, seg_enabled: bool,
) -> None:
    """``v3.enabled=False`` 或 ``v3.federation.enabled=False`` 时全部互联路由回 404。"""
    cfg = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True},
        "v3": {"enabled": v3_enabled, "federation": {"enabled": seg_enabled}},
    })
    composer = compose_all(cfg, modules=["server.composition.federation", "tests.fakes.composition"])
    app = _make_v2_app(composer)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1",
    ) as client:
        for method, path in (
            ("GET", "/v2/federation/identity"),
            ("POST", "/v2/federation/inbox"),
            ("POST", "/v2/federation/invites"),
            ("POST", "/v2/federation/invites/accept"),
            ("GET", "/v2/federation/bindings"),
            ("POST", "/v2/federation/bindings/bnd_1/leave"),
        ):
            res = await client.request(method, path)
            assert res.status_code == 404, (method, path, res.status_code)


# ---- 4. 双独立 ASGI 实例跨机 HTTP 互联端到端 ----


class _DualHostTransport(httpx.AsyncBaseTransport):
    """按 host:port 把 HTTP 请求路由到两台独立 ASGI 实例（模拟两台不同服务器）。"""

    def __init__(self, routes: dict[str, httpx.ASGITransport]) -> None:
        """``routes`` 是 ``host:port -> ASGITransport``。"""
        self._routes = routes

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """把出站 HTTP 请求交给对应的目标 ASGI 实例处理。"""
        netloc = f"{request.url.host}:{request.url.port}"
        target = self._routes.get(netloc)
        if target is None:
            raise httpx.ConnectError(f"未知目标主机：{netloc}")
        return await target.handle_async_request(request)


def _build_node_instance(
    *,
    public_url: str,
    owners: dict[str, tuple[str, str]],
    admin_pairs: list[tuple[str, str]],
    shared_http: _DualHostTransport,
    clock: _FixedClock,
) -> tuple[FastAPI, Composer, MemoryStorage]:
    """起一台独立玄圃节点：独立 ``MemoryStorage``、独立 ``SecretVault``、独立 ``FastAPI``。"""
    storage = MemoryStorage(clock=clock.now)
    vault = MemorySecretVault()
    profiles = FakeOwnerProfiles()
    org_ids: set[str] = set()
    for oid, (kind, name) in owners.items():
        profiles.set(oid, display_name=name, kind=kind)
        if kind == "organization":
            org_ids.add(oid)
    admins = FakeOrgAdminVerifier()
    for person_id, org_id in admin_pairs:
        admins.grant(person_id, org_id, display_name=owners[org_id][1])
    issuer = FakeScopeIssuer(organizations=org_ids, org_admins=admins)

    cfg = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "public_url": public_url,
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True},
        "v3": {"enabled": True, "federation": {"enabled": True, "allow_http_loopback_only": True}},
    })

    identity = VaultFederationIdentity(
        storage=lambda: storage,
        vault=lambda: vault,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        endpoint_for=lambda _oid: f"{public_url.rstrip('/')}/v2/federation/inbox",
    )
    inbox = VerifiedInbox(
        storage=lambda: storage,
        identity=lambda: identity,
        issuer=lambda: issuer,
        clock=clock.now,
    )
    https = HttpsTransport(allow_http_loopback_only=True, http_transport=shared_http)
    transport = RouterTransport(
        loopback=LoopbackTransport(inbox.receive_raw),
        https=https,
        identity=lambda: identity,
    )
    outbox = ReliableOutbox(
        storage=lambda: storage,
        identity=lambda: identity,
        transport=lambda: transport,
        issuer=lambda: issuer,
        clock=clock.now,
        inbox=lambda: inbox,
    )
    registry = DocumentMembershipRegistry(
        storage=lambda: storage,
        identity=lambda: identity,
        outbox=lambda: outbox,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        clock=clock.now,
    )
    seal_key = SealKey()
    gate = GovernedGate(
        storage=lambda: storage,
        budget=FakeBudget,
        clock=clock.now,
        table="v3",
        seal_key=seal_key,
        profiles=lambda: profiles,
    )
    bus = InMemoryCommandBus(
        gate,
        deferred=DocumentDeferredStore(storage, clock=clock.now),
        clock=clock,
        seal_key=seal_key,
        v2=True,
        v3=True,
    )
    cmds = FederationCommands(lambda: registry)
    for spec in command_specs(cmds):
        bus.register(spec)
    for q in query_specs(cmds):
        bus.register_query(q)

    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2, v3=cfg.v3)
    for port_type, impl in (
        (Storage, storage),
        (SecretVault, vault),
        (OwnerProfiles, profiles),
        (ScopeIssuer, issuer),
        (OrgAdminVerifier, admins),
        (WallClock, clock),
        (Gate, gate),
        (CommandBus, bus),
        (FederationIdentity, identity),
        (FederationOutbox, outbox),
        (FederationInbox, inbox),
        (MembershipRegistry, registry),
    ):
        composer.provide(port_type, impl)
    composer.finish()
    app = _make_v2_app(composer)
    return app, composer, storage


async def test_two_independent_asgi_instances_end_to_end() -> None:
    """两台完全独立的 ASGI 玄圃节点经 HTTP 跑通身份查询、邀请握手、交办投递、防篡改防重放与退出。"""
    clock = _FixedClock()
    routes: dict[str, httpx.ASGITransport] = {}
    shared_http = _DualHostTransport(routes)

    org_app, org_composer, org_storage = _build_node_instance(
        public_url="http://127.0.0.1:18081",
        owners={"own_admin": ("person", "管理员"), "own_org": ("organization", "玄圃工作室")},
        admin_pairs=[("own_admin", "own_org")],
        shared_http=shared_http,
        clock=clock,
    )
    member_app, member_composer, member_storage = _build_node_instance(
        public_url="http://127.0.0.1:18082",
        owners={"own_alice": ("person", "爱丽丝")},
        admin_pairs=[],
        shared_http=shared_http,
        clock=clock,
    )
    routes["127.0.0.1:18081"] = httpx.ASGITransport(app=org_app)
    routes["127.0.0.1:18082"] = httpx.ASGITransport(app=member_app)

    org_headers = {"X-Test-Owner": "own_admin", "X-Xuanpu-Owner": "own_org"}
    alice_headers = {"X-Test-Owner": "own_alice"}

    async with AsyncExitStack() as stack:
        org_http = await stack.enter_async_context(
            httpx.AsyncClient(transport=routes["127.0.0.1:18081"], base_url="http://127.0.0.1:18081"),
        )
        alice_http = await stack.enter_async_context(
            httpx.AsyncClient(transport=routes["127.0.0.1:18082"], base_url="http://127.0.0.1:18082"),
        )

        # 1. 公开身份接口（登录后取自己 + 匿名按 ?owner_id= 核对公钥）
        id_res = await org_http.get("/v2/federation/identity", headers=org_headers)
        assert id_res.status_code == 200
        org_peer = id_res.json()
        assert org_peer["endpoint"] == "http://127.0.0.1:18081/v2/federation/inbox"
        pub_lookup = await org_http.get("/v2/federation/identity", params={"owner_id": "own_org"})
        assert pub_lookup.status_code == 200 and pub_lookup.json() == org_peer

        # 2. 组织管理员签发邀请 -> 爱丽丝跨实例接受邀请（自动 POST /v2/federation/inbox）
        inv_res = await org_http.post(
            "/v2/federation/invites", json={"ttl_hours": 48}, headers=org_headers,
        )
        assert inv_res.status_code == 200 and inv_res.json()["ok"] is True
        invite = inv_res.json()["data"]["invite"]

        acc_res = await alice_http.post(
            "/v2/federation/invites/accept", json={"invite": invite}, headers=alice_headers,
        )
        assert acc_res.status_code == 200 and acc_res.json()["ok"] is True
        binding = acc_res.json()["data"]["binding"]
        binding_id = binding["binding_id"]

        # 两台独立实例各自查到同号 active 绑定
        org_binds = (await org_http.get("/v2/federation/bindings", headers=org_headers)).json()
        alice_binds = (await alice_http.get("/v2/federation/bindings", headers=alice_headers)).json()
        assert [b["binding_id"] for b in org_binds["bindings"]] == [binding_id]
        assert [b["binding_id"] for b in alice_binds["bindings"]] == [binding_id]

        # 3. 组织向爱丽丝跨机发送交办
        org_outbox = cast("FederationOutbox", org_composer.port(FederationOutbox))
        org_scope = await cast("ScopeIssuer", org_composer.port(ScopeIssuer)).org_admin(
            OwnerId("own_admin"), OwnerId("own_org"),
        )
        asg_env_id = await org_outbox.send(
            org_scope,
            wire.BindingId(binding_id),
            topic="assignment.dispatch",
            payload={"assignment_id": "asg_cross_1", "seat_id": "seat_1", "brief": "跨机核对合同"},
            idempotency_key="asg_cross_1",
        )
        alice_events = await member_storage.read(
            scope_for("own_alice"), types={"federation.EnvelopeReceived"},
        )
        assert any(e.payload["envelope_id"] == asg_env_id for e in alice_events)

        # 4. 直打 POST /v2/federation/inbox（无会话 Cookie）：篡改 401、重投幂等 202、重放 401
        alice_ident = cast("FederationIdentity", member_composer.port(FederationIdentity))
        unsigned = FederationEnvelope(
            envelope_id=f"fenv_{ULID()}",
            binding_id=wire.BindingId(binding_id),
            sender_key=binding["member_peer"]["public_key"],
            recipient_key=org_peer["public_key"],
            topic="assignment.update",
            payload={"assignment_id": "asg_cross_1", "state": "accepted"},
            sent_at=clock.now(),
            nonce="de" * 16,
            signature="",
        )
        good_sig = await alice_ident.sign(scope_for("own_alice"), wire.envelope_signing_bytes(unsigned))
        good_env = replace(unsigned, signature=good_sig)
        good_raw = json.dumps(wire.envelope_to_wire(good_env), ensure_ascii=False).encode("utf-8")

        tampered = replace(good_env, payload={"assignment_id": "asg_cross_1", "state": "declined"})
        bad_res = await org_http.post(
            "/v2/federation/inbox",
            content=json.dumps(wire.envelope_to_wire(tampered)).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert bad_res.status_code == 401
        assert bad_res.json()["error"]["code"] == "federation_signature_invalid"

        r1 = await org_http.post(
            "/v2/federation/inbox", content=good_raw, headers={"Content-Type": "application/json"},
        )
        r2 = await org_http.post(
            "/v2/federation/inbox", content=good_raw, headers={"Content-Type": "application/json"},
        )
        assert r1.status_code == 202 and r2.status_code == 202
        assert r1.json() == {"accepted": True, "envelope_id": good_env.envelope_id}
        org_received = await org_storage.read(
            scope_for("own_org"), types={"federation.EnvelopeReceived"},
        )
        assert [e.payload["envelope_id"] for e in org_received].count(good_env.envelope_id) == 1

        # 换新 envelope_id 复用旧 nonce -> 401
        replay_unsigned = replace(unsigned, envelope_id=f"fenv_{ULID()}")
        replay_env = replace(
            replay_unsigned,
            signature=await alice_ident.sign(
                scope_for("own_alice"), wire.envelope_signing_bytes(replay_unsigned),
            ),
        )
        replay_res = await org_http.post(
            "/v2/federation/inbox",
            content=json.dumps(wire.envelope_to_wire(replay_env)).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert replay_res.status_code == 401
        assert replay_res.json()["error"]["code"] == "federation_replay"

        # 5. 爱丽丝退出 -> 跨机送 member.leave -> 组织侧同步 exited，后续发信 403
        leave_res = await alice_http.post(
            f"/v2/federation/bindings/{binding_id}/leave",
            json={"reason": "项目结束"},
            headers=alice_headers,
        )
        assert leave_res.status_code == 200 and leave_res.json()["ok"] is True
        org_active = (await org_http.get("/v2/federation/bindings", headers=org_headers)).json()
        assert org_active["bindings"] == []

        after_unsigned = replace(unsigned, envelope_id=f"fenv_{ULID()}", nonce="ef" * 16)
        after_env = replace(
            after_unsigned,
            signature=await alice_ident.sign(
                scope_for("own_alice"), wire.envelope_signing_bytes(after_unsigned),
            ),
        )
        after_res = await org_http.post(
            "/v2/federation/inbox",
            content=json.dumps(wire.envelope_to_wire(after_env)).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        assert after_res.status_code == 403
        assert after_res.json()["error"]["code"] == "binding_inactive"
