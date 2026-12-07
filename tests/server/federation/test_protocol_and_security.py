"""O1 互联协议规范、密码学篡改、防重放、邀请生命周期、发件箱重试与注销导出测试。"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from ulid import ULID

from server.composition import import_event_modules
from server.kernel.errors import InvalidRequestError
from server.kernel.export import DocumentExportable
from server.kernel.federation import schemas, wire
from server.kernel.federation.exportable import FederationExportable
from server.kernel.federation.identity_service import VaultFederationIdentity
from server.kernel.federation.inbox import VerifiedInbox
from server.kernel.federation.membership import DocumentMembershipRegistry
from server.kernel.federation.outbox import ReliableOutbox
from server.kernel.federation.ports import (
    BindingInactive,
    FederationEnvelope,
    FederationSignatureInvalid,
    InviteExpired,
    ReplayDetected,
)
from server.kernel.federation.store import (
    COLL_INBOX,
    COLL_NONCE,
    COLL_OUTBOX,
    PRIVATE_KEY_SECRET_NAME,
    FederationDeliveryError,
    InviteConsumed,
)
from server.kernel.federation.transport import LoopbackTransport
from server.kernel.scope import Actor, Compartment
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeScopeIssuer, scope_for
from tests.fakes.secrets import MemorySecretVault

T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
A = scope_for("own_a")
B = scope_for("own_b")
C = scope_for("own_c")
ORG = scope_for("own_o", Actor("owner", "own_a"))


class _Clock:
    """可拨动的测试时钟。"""

    def __init__(self, start: datetime = T0) -> None:
        """从 ``start`` 开始。"""
        self.now = start

    def __call__(self) -> datetime:
        """返回当前时刻。"""
        return self.now


class _MemorySink:
    """收集 ``Exportable`` 写出的 JSONL 与文件。"""

    def __init__(self) -> None:
        """初始化空导出包。"""
        self.jsonl: dict[str, list[dict[str, Any]]] = {}
        self.files: dict[str, bytes] = {}

    def write_jsonl(self, name: str, rows: Any) -> None:
        """记录一份 JSONL。"""
        self.jsonl[name] = list(rows)

    def write_file(self, path: str, data: bytes) -> None:
        """记录一个文件。"""
        self.files[path] = data


def _setup_rig(
    *, max_retries: int = 3, replay_window_seconds: int = 300,
) -> tuple[
    MemoryStorage,
    MemorySecretVault,
    VaultFederationIdentity,
    VerifiedInbox,
    ReliableOutbox,
    DocumentMembershipRegistry,
    _Clock,
    list[bytes],
]:
    """搭一套完整内存 O1 互联夹具，并截获 Loopback 原始 JSON 字节。"""
    import_event_modules()
    clock = _Clock()
    storage = MemoryStorage(clock=clock)
    vault = MemorySecretVault()
    profiles = FakeOwnerProfiles()
    for oid, name in (("own_a", "甲"), ("own_b", "乙"), ("own_c", "丙")):
        profiles.set(oid, display_name=name, kind="person")
    profiles.set("own_o", display_name="某组织", kind="organization")
    issuer = FakeScopeIssuer(organizations={"own_o"})
    wire_bytes: list[bytes] = []

    identity = VaultFederationIdentity(
        storage=lambda: storage,
        vault=lambda: vault,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
    )
    inbox = VerifiedInbox(
        storage=lambda: storage,
        identity=lambda: identity,
        issuer=lambda: issuer,
        clock=clock,
        replay_window_seconds=replay_window_seconds,
    )
    transport = LoopbackTransport(inbox.receive_raw, on_wire=wire_bytes.append)
    outbox = ReliableOutbox(
        storage=lambda: storage,
        identity=lambda: identity,
        transport=lambda: transport,
        issuer=lambda: issuer,
        clock=clock,
        max_retries=max_retries,
        inbox=lambda: inbox,
    )
    registry = DocumentMembershipRegistry(
        storage=lambda: storage,
        identity=lambda: identity,
        outbox=lambda: outbox,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        clock=clock,
    )
    return storage, vault, identity, inbox, outbox, registry, clock, wire_bytes


def test_all_six_json_schemas_valid_and_strict() -> None:
    """6 份 Draft 2020-12 Schema 全部齐备合法，放行合法载荷并拒绝多余字段。"""
    for filename in schemas.SCHEMA_FILES:
        assert (schemas.SCHEMA_DIR / filename).is_file()
    schemas.validate_payload("assignment.dispatch", {
        "assignment_id": "asg_1", "seat_id": "seat_1", "brief": "整理季度报表", "state": "dispatched",
    })
    schemas.validate_payload("approval.request", {
        "decision_id": "dec_1", "action": "organization.set_goal", "summary": "设定目标",
    })
    schemas.validate_payload("approval.decision", {
        "decision_id": "dec_1", "approved": True, "reason": "同意",
    })
    schemas.validate_payload("directory.sync", {
        "kind": "goals_sync",
        "goals": [{
            "goal_id": "goal_1", "title": "上线第三版", "deadline": "2026-12-31",
            "responsible_seat_id": "seat_1", "priority": 1, "state": "active",
        }],
    })
    schemas.validate_payload("receipt.ack", {"ref": "fenv_1", "status": "accepted"})
    schemas.validate_payload("member.leave", {"reason": "离职"})
    schemas.validate_payload("cache.purge_request", {"realm_id": "rlm_1"})
    with pytest.raises(InvalidRequestError):
        schemas.validate_payload("assignment.update", {
            "assignment_id": "asg_1", "state": "accepted", "private_note": "偷塞字段",
        })
    with pytest.raises(InvalidRequestError):
        schemas.validate_payload("receipt.ack", {})


async def test_tampering_any_field_or_wrong_key_leaves_zero_inbox_messages() -> None:
    """篡改 payload/topic/sent_at/nonce 任意 1 字节或换别人私钥签名，均 401 且收件箱 0 条。"""
    storage, _, identity, inbox, _, registry, _, _ = _setup_rig()
    invite = await registry.issue_invite(ORG)
    binding = await registry.accept_invite(A, invite)
    # 握手本身在组织侧落了 1 条 invite.accept；记录当前数量
    before = len((await storage.documents.query(ORG, COLL_INBOX)).items)

    unsigned = FederationEnvelope(
        envelope_id=f"fenv_{ULID()}",
        binding_id=binding.binding_id,
        sender_key=binding.member_peer.public_key,
        recipient_key=binding.org_peer.public_key,
        topic="assignment.update",
        payload={"assignment_id": "asg_1", "state": "accepted"},
        sent_at=T0,
        nonce="11" * 16,
        signature="",
    )
    good = replace(unsigned, signature=await identity.sign(A, wire.envelope_signing_bytes(unsigned)))
    wrong_signer = replace(
        unsigned, signature=await identity.sign(B, wire.envelope_signing_bytes(unsigned)),
    )
    tampered_cases = [
        replace(good, payload={"assignment_id": "asg_1", "state": "declined"}),
        replace(good, topic="assignment.deliver"),
        replace(good, sent_at=T0 + timedelta(seconds=1)),
        replace(good, nonce="12" + "11" * 15),
        wrong_signer,
    ]
    for bad in tampered_cases:
        with pytest.raises(FederationSignatureInvalid) as exc:
            await inbox.receive(bad)
        assert exc.value.status == 401
        assert exc.value.code == "federation_signature_invalid"
    after = len((await storage.documents.query(ORG, COLL_INBOX)).items)
    assert after == before


async def test_replay_301s_and_nonce_sweep() -> None:
    """时间窗 301 秒拒收；超过 2 倍窗口的 nonce 文档可被清扫。"""
    storage, _, identity, inbox, _, registry, clock, _ = _setup_rig(replay_window_seconds=300)
    invite = await registry.issue_invite(ORG)
    binding = await registry.accept_invite(A, invite)

    unsigned = FederationEnvelope(
        envelope_id=f"fenv_{ULID()}",
        binding_id=binding.binding_id,
        sender_key=binding.member_peer.public_key,
        recipient_key=binding.org_peer.public_key,
        topic="assignment.update",
        payload={"assignment_id": "asg_1", "state": "accepted"},
        sent_at=T0,
        nonce="ab" * 16,
        signature="",
    )
    env = replace(unsigned, signature=await identity.sign(A, wire.envelope_signing_bytes(unsigned)))
    clock.now = T0 + timedelta(seconds=301)
    with pytest.raises(ReplayDetected) as exc:
        await inbox.receive(env)
    assert exc.value.status == 401

    clock.now = T0 + timedelta(seconds=10)
    assert await inbox.receive(env) == env.envelope_id
    nonces_before = (await storage.documents.query(ORG, COLL_NONCE)).items
    assert len(nonces_before) >= 1

    # 拨钟超过 2 倍时间窗（600s），清扫过期 nonce
    clock.now = T0 + timedelta(seconds=700)
    swept = await inbox.sweep_expired_nonces(ORG)
    assert swept >= 1
    assert (await storage.documents.query(ORG, COLL_NONCE)).items == []


async def test_invite_single_use_multi_use_revoked_and_tampered_endpoint() -> None:
    """单次邀请被第二人接受抛 409 invite_consumed；撤回抛 403；篡改 endpoint 抛 401。"""
    _, _, _, _, _, registry, _, _ = _setup_rig()
    single = await registry.issue_invite(ORG, max_uses=1)
    with pytest.raises(FederationSignatureInvalid):
        tampered = replace(
            single, org_peer=replace(single.org_peer, endpoint="https://evil.example/inbox"),
        )
        await registry.accept_invite(A, tampered)

    await registry.accept_invite(A, single)
    with pytest.raises(InviteConsumed) as exc:
        await registry.accept_invite(B, single)
    assert exc.value.status == 409
    assert exc.value.code == "invite_consumed"

    multi = await registry.issue_invite(ORG, max_uses=2)
    await registry.accept_invite(B, multi)
    await registry.accept_invite(C, multi)
    # 撤回另一张邀请
    revokable = await registry.issue_invite(ORG)
    await registry.revoke_invite(ORG, revokable.invite_id)
    assert all(item["invite"]["invite_id"] != revokable.invite_id
               for item in await registry.list_invites(ORG))
    # 用第三人或退出的成员验证已撤回邀请被拒
    b_bindings = await registry.list_bindings(B, state="active")
    await registry.leave(B, b_bindings[0].binding_id)
    with pytest.raises(InviteExpired):
        await registry.accept_invite(B, revokable)


async def test_leave_allows_one_cache_purge_and_stage_actor_for_assignment() -> None:
    """退出后业务信封 403，过渡期允许收一次 cache.purge_request；交办收件用管家身份与组织隔间标签。"""
    storage, _, identity, inbox, outbox, registry, clock, wire_bytes = _setup_rig()
    invite = await registry.issue_invite(ORG)
    binding = await registry.accept_invite(A, invite)

    # 组织派发交办：验证成员侧收件箱标签为组织隔间 external，事件 actor 为 butler 以便进舞台
    env_id = await outbox.send(
        ORG, binding.binding_id,
        topic="assignment.dispatch",
        payload={"assignment_id": "asg_9", "seat_id": "seat_1", "brief": "核对报价"},
        idempotency_key="asg_9",
    )
    msg_doc = await storage.documents.get(A, COLL_INBOX, env_id)
    assert msg_doc is not None
    assert msg_doc.label.compartment == Compartment("realm", binding.compartment_id)
    assert msg_doc.label.trust == "external"
    events = await storage.read(A, types={"federation.EnvelopeReceived"})
    assert events[-1].actor == Actor("butler", "butler")
    # 确认同机 Loopback 每封信都真实经过 UTF-8 JSON 序列化且不含私钥
    assert len(wire_bytes) >= 2
    assert all(b"private" not in raw for raw in wire_bytes)
    assert json.loads(wire_bytes[-1].decode("utf-8"))["topic"] == "assignment.dispatch"

    # 退出后组织发一次 cache.purge_request 放行，第二次拒收；assignment.dispatch 拒收
    await registry.leave(A, binding.binding_id, reason="离开")
    org_peer = await identity.ensure_identity(ORG)
    member_peer = await identity.ensure_identity(A)

    async def _send_raw_from_org(topic: Any, payload: dict[str, Any], nonce: str) -> str:
        """构造并投递一封来自组织的签名信。"""
        unsigned = FederationEnvelope(
            envelope_id=f"fenv_{ULID()}",
            binding_id=binding.binding_id,
            sender_key=org_peer.public_key,
            recipient_key=member_peer.public_key,
            topic=topic,
            payload=payload,
            sent_at=clock(),
            nonce=nonce,
            signature="",
        )
        signed = replace(
            unsigned, signature=await identity.sign(ORG, wire.envelope_signing_bytes(unsigned)),
        )
        return await inbox.receive(signed)

    await _send_raw_from_org("cache.purge_request", {"realm_id": binding.compartment_id}, "c1" * 16)
    with pytest.raises(BindingInactive):
        await _send_raw_from_org(
            "cache.purge_request", {"realm_id": binding.compartment_id}, "c2" * 16,
        )
    with pytest.raises(BindingInactive):
        await _send_raw_from_org("assignment.dispatch", {"assignment_id": "asg_after"}, "c3" * 16)


async def test_outbox_backoff_retries_and_marks_unknown_after_max_retries() -> None:
    """传输瞬时失败按指数退避重试，超 ``outbox_max_retries`` 记为 ``unknown`` 不静默丢弃。"""
    import_event_modules()
    clock = _Clock()
    storage = MemoryStorage(clock=clock)
    vault = MemorySecretVault()
    profiles = FakeOwnerProfiles()
    profiles.set("own_a", display_name="甲", kind="person")
    profiles.set("own_o", display_name="某组织", kind="organization")
    issuer = FakeScopeIssuer(organizations={"own_o"})
    identity = VaultFederationIdentity(
        storage=lambda: storage, vault=lambda: vault, profiles=lambda: profiles, issuer=lambda: issuer,
    )
    inbox = VerifiedInbox(
        storage=lambda: storage, identity=lambda: identity, issuer=lambda: issuer, clock=clock,
    )
    loopback = LoopbackTransport(inbox.receive_raw)
    fail_business = {"on": False}

    class _FlakyTransport:
        """握手直通，业务信封按开关模拟远端宕机。"""

        async def deliver(self, endpoint: str, envelope: FederationEnvelope) -> str:
            """开关打开且为业务信封时抛瞬时传输错。"""
            if fail_business["on"] and envelope.topic == "assignment.update":
                raise FederationDeliveryError("远端超时")
            return await loopback.deliver(endpoint, envelope)

    outbox = ReliableOutbox(
        storage=lambda: storage,
        identity=lambda: identity,
        transport=_FlakyTransport,
        issuer=lambda: issuer,
        clock=clock,
        max_retries=2,
        inbox=lambda: inbox,
    )
    registry = DocumentMembershipRegistry(
        storage=lambda: storage,
        identity=lambda: identity,
        outbox=lambda: outbox,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        clock=clock,
    )
    binding = await registry.accept_invite(A, await registry.issue_invite(ORG))
    fail_business["on"] = True

    env_id = await outbox.send(
        A, binding.binding_id,
        topic="assignment.update",
        payload={"assignment_id": "asg_1", "state": "accepted"},
        idempotency_key="retry_me",
    )
    doc1 = await storage.documents.get(A, COLL_OUTBOX, env_id)
    assert doc1 is not None and doc1.body["state"] == "pending" and doc1.body["attempts"] == 1

    # 未到退避时间点不重复打
    assert await outbox.deliver_pending(A) == 0
    # 第 2 次尝试失败（仍 pending）
    clock.now += timedelta(seconds=5)
    assert await outbox.deliver_pending(A) == 1
    doc2 = await storage.documents.get(A, COLL_OUTBOX, env_id)
    assert doc2 is not None and doc2.body["state"] == "pending" and doc2.body["attempts"] == 2
    # 第 3 次尝试超 max_retries=2 -> 记为 unknown
    clock.now += timedelta(seconds=10)
    assert await outbox.deliver_pending(A) == 1
    doc3 = await storage.documents.get(A, COLL_OUTBOX, env_id)
    assert doc3 is not None and doc3.body["state"] == "unknown" and doc3.body["attempts"] == 3
    assert doc3.body["last_error"] is not None

    # 若在超限前远端恢复，后台重试最终送达
    env_ok = await outbox.send(
        A, binding.binding_id,
        topic="assignment.update",
        payload={"assignment_id": "asg_2", "state": "accepted"},
        idempotency_key="recover_me",
    )
    fail_business["on"] = False
    clock.now += timedelta(seconds=5)
    assert await outbox.run_once() == 1
    doc_ok = await storage.documents.get(A, COLL_OUTBOX, env_ok)
    assert doc_ok is not None and doc_ok.body["state"] == "delivered"


async def test_export_excludes_private_key_and_erase_leaves_and_destroys_key() -> None:
    """导出包不含私钥；注销时通知活跃绑定退出并销毁 ``SecretVault`` 中的私钥。"""
    storage, vault, identity, _, _, registry, _, _ = _setup_rig()
    binding = await registry.accept_invite(A, await registry.issue_invite(ORG))
    priv_value = await vault.get("own_a", PRIVATE_KEY_SECRET_NAME)

    sink = _MemorySink()
    doc_export = DocumentExportable(storage, events=storage, inventory=storage)
    fed_export = FederationExportable(
        registry=lambda: registry, vault=lambda: vault, identity=lambda: identity,
    )
    await doc_export.export(A, sink)
    await fed_export.export(A, sink)
    serialized = json.dumps(sink.jsonl, ensure_ascii=False)
    assert priv_value not in serialized

    await fed_export.erase(A)
    assert await vault.names("own_a") == []
    # 组织侧已收到 member.leave 同步退出
    org_binding = await registry.get_binding(ORG, binding.binding_id)
    assert org_binding is not None and org_binding.state == "exited"
    # 路由缓存已清除
    peer = binding.member_peer
    assert await identity.find_owner_by_public_key(peer.public_key) == "own_a"  # 文档仍在则可重扫
    await doc_export.erase(A)
    identity.evict_owner(A.owner_id)
    assert await identity.find_owner_by_public_key(peer.public_key) is None
