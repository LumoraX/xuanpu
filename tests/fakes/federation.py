"""互联的假实现 ``FakeFederationNetwork``（W4-0 契约稿第 5 节）：同一进程里的几个玄圃经签名信封往来。

每位主人一个 ``_Node``，只存自己的钥匙、绑定、发件记录、已收信封与事件；主人之间**不共享任何
存储**，往来一律经 ``_transmit``：信封先序列化成 JSON 字符串（记进 ``wire_log``），再在对方那边
反序列化、用真实 Ed25519 验签、按时间窗与 ``nonce`` 防重放、核绑定，通过后才记进对方的事件。
网络只持有「公钥 → 主人」的路由表（相当于地址簿），不替任何一方读对方的数据。
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.federation import wire
from server.kernel.federation.events import (
    EnvelopeReceived,
    EnvelopeSent,
    IdentityCreated,
    InviteIssued,
    MemberJoined,
    MemberLeft,
)
from server.kernel.federation.ports import (
    BindingId,
    BindingInactive,
    FederationEnvelope,
    FederationSignatureInvalid,
    InviteExpired,
    MembershipBinding,
    OrgInvite,
    PeerNode,
    ReplayDetected,
)
from server.kernel.scope import OwnerId

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from pydantic import BaseModel

    from server.kernel.federation.ports import FederationTopic
    from server.kernel.owner.domain import OwnerKind
    from server.kernel.scope import Scope


@dataclass
class _Node:
    """一位主人自己的互联数据；别的主人碰不到。"""

    owner_id: OwnerId
    kind: OwnerKind
    display_name: str
    private_key: bytes | None = None
    peer: PeerNode | None = None
    bindings: dict[str, MembershipBinding] = field(default_factory=dict)
    invites: dict[str, OrgInvite] = field(default_factory=dict)
    sent_keys: dict[str, str] = field(default_factory=dict)
    seen_envelopes: set[str] = field(default_factory=set)
    nonces: set[tuple[str, str]] = field(default_factory=set)
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def record(self, name: str, event: BaseModel) -> None:
        """按事件模型校验后记一条事件（与事件日志落库的形状相同）。"""
        self.events.append((name, event.model_dump(mode="json")))


class FakeFederationNetwork:
    """内存版的 ``FederationIdentity``、``FederationOutbox``、``FederationInbox`` 与
    ``MembershipRegistry``，同一个对象同时满足四个端口。"""

    def __init__(self, clock: Callable[[], datetime], *, replay_window_seconds: int = 300) -> None:
        """时钟必须注入；重放时间窗缺省与配置 ``federation.replay_window_seconds`` 相同。"""
        self._clock = clock
        self._window = timedelta(seconds=replay_window_seconds)
        self._nodes: dict[str, _Node] = {}
        self._routes: dict[str, str] = {}
        self.wire_log: list[str] = []
        """主人之间往来的每一封信的 JSON 原文，按先后。"""

    def add_owner(self, owner_id: str, kind: OwnerKind, display_name: str) -> None:
        """登记一位主人（相当于目录里有这位活跃主人）；重复登记抛 ``ConflictError``。"""
        if owner_id in self._nodes:
            raise ConflictError(f"主人 {owner_id} 已登记")
        self._nodes[owner_id] = _Node(OwnerId(owner_id), kind, display_name)

    def events(self, owner_id: str, name: str | None = None) -> list[dict[str, Any]]:
        """测试用：某位主人的事件载荷（可按事件名筛），按先后。"""
        node = self._node(owner_id)
        return [payload for n, payload in node.events if name is None or n == name]

    async def received(self, scope: Scope) -> list[dict[str, Any]]:
        """契约钩子：本主人的 ``federation.EnvelopeReceived`` 载荷。"""
        return self.events(scope.owner_id, "federation.EnvelopeReceived")

    def _node(self, owner_id: str) -> _Node:
        """取主人的节点；没登记抛 ``NotFoundError``。"""
        node = self._nodes.get(owner_id)
        if node is None:
            raise NotFoundError(f"主人 {owner_id} 不存在")
        return node

    # ---- FederationIdentity ----

    def _identity(self, owner_id: str) -> tuple[_Node, PeerNode, bytes]:
        """取（必要时生成）主人的身份，交回节点、公开身份与私钥。"""
        node = self._node(owner_id)
        if node.private_key is None or node.peer is None:
            node.private_key = wire.generate_private_key()
            public_key = wire.public_key_of(node.private_key)
            node.peer = PeerNode(node.owner_id, node.kind, node.display_name, public_key,
                                 f"loopback://{owner_id}")
            self._routes[public_key] = owner_id
            node.record("federation.IdentityCreated",
                        IdentityCreated(owner_id=owner_id, public_key=public_key))
        return node, node.peer, node.private_key

    async def ensure_identity(self, scope: Scope) -> PeerNode:
        """取本主人的互联身份，没有就生成。"""
        return self._identity(scope.owner_id)[1]

    async def sign(self, scope: Scope, data: bytes) -> str:
        """用本主人的私钥签名。"""
        return wire.sign_bytes(self._identity(scope.owner_id)[2], data)

    def verify(self, public_key: str, data: bytes, signature: str) -> bool:
        """验签。"""
        return wire.verify_signature(public_key, data, signature)

    # ---- FederationOutbox ----

    async def send(self, scope: Scope, binding_id: BindingId, *, topic: FederationTopic,
                   payload: Mapping[str, Any], idempotency_key: str) -> str:
        """按绑定发信；绑定不在本主人名下或已退出抛 ``BindingInactive``。"""
        node = self._node(scope.owner_id)
        if idempotency_key in node.sent_keys:
            return node.sent_keys[idempotency_key]
        binding = node.bindings.get(binding_id)
        if binding is None or binding.state != "active":
            raise BindingInactive(f"绑定 {binding_id} 不在或已退出")
        envelope_id = self._deliver(node, binding, topic, payload)
        node.sent_keys[idempotency_key] = envelope_id
        return envelope_id

    def _counterpart(self, node: _Node, binding: MembershipBinding) -> PeerNode:
        """绑定里另一方的公开身份。"""
        return binding.member_peer if node.owner_id == binding.org_owner_id else binding.org_peer

    def _deliver(self, node: _Node, binding: MembershipBinding, topic: FederationTopic,
                 payload: Mapping[str, Any]) -> str:
        """装封、签名、经线上投给绑定的另一方，记一条 ``EnvelopeSent``；交回信封号。"""
        _, me, private_key = self._identity(node.owner_id)
        unsigned = FederationEnvelope(
            f"fenv_{ULID()}", binding.binding_id, me.public_key,
            self._counterpart(node, binding).public_key, topic, dict(payload), self._clock(),
            secrets.token_hex(16), "")
        envelope = replace(unsigned, signature=wire.sign_bytes(
            private_key, wire.envelope_signing_bytes(unsigned)))
        self._transmit(envelope)
        node.record("federation.EnvelopeSent", EnvelopeSent(
            envelope_id=envelope.envelope_id, binding_id=binding.binding_id, topic=topic,
            summary=f"发出 {topic}"))
        return envelope.envelope_id

    def _transmit(self, envelope: FederationEnvelope) -> None:
        """同机传输也走一遍 JSON 序列化与反序列化，再交对方收件箱。"""
        text = json.dumps(wire.envelope_to_wire(envelope), ensure_ascii=False)
        self.wire_log.append(text)
        self._receive(wire.envelope_from_wire(json.loads(text)))

    # ---- FederationInbox ----

    async def receive(self, envelope: FederationEnvelope) -> str:
        """收一封信（契约稿第 5 节的收件规则）。"""
        return self._receive(envelope)

    def _receive(self, envelope: FederationEnvelope) -> str:
        """验签 → 幂等 → 时间窗 → ``nonce`` → 按主题处理 → 记 ``EnvelopeReceived``。"""
        owner_id = self._routes.get(envelope.recipient_key)
        if owner_id is None:
            raise NotFoundError("本机没有这个收件玄圃")
        node = self._node(owner_id)
        if not wire.verify_signature(envelope.sender_key, wire.envelope_signing_bytes(envelope),
                                     envelope.signature):
            raise FederationSignatureInvalid("信封签名验不过")
        if envelope.envelope_id in node.seen_envelopes:
            return envelope.envelope_id
        if abs(self._clock() - envelope.sent_at) > self._window:
            raise ReplayDetected("信封的发出时间不在时间窗内")
        if (envelope.sender_key, envelope.nonce) in node.nonces:
            raise ReplayDetected("信封的 nonce 已经收过")
        sender = self._handle(node, envelope)
        node.nonces.add((envelope.sender_key, envelope.nonce))
        node.seen_envelopes.add(envelope.envelope_id)
        node.record("federation.EnvelopeReceived", EnvelopeReceived(
            envelope_id=envelope.envelope_id, binding_id=envelope.binding_id,
            topic=envelope.topic, sender_owner_id=sender, summary=f"收到 {envelope.topic}"))
        return envelope.envelope_id

    def _handle(self, node: _Node, envelope: FederationEnvelope) -> str:
        """按主题处理；交回发送方的主人 id。新绑定只在 ``invite.accept`` 与管理员同步时建。"""
        if envelope.topic == "invite.accept":
            return self._on_accept(node, envelope)
        if envelope.topic == "directory.sync" and envelope.payload.get("kind") == "admin_binding":
            return self._on_admin_binding(node, envelope)
        binding = node.bindings.get(envelope.binding_id)
        if (binding is None or binding.state != "active"
                or self._counterpart(node, binding).public_key != envelope.sender_key):
            raise BindingInactive(f"绑定 {envelope.binding_id} 不在、已退出或发信人不对")
        if envelope.topic == "member.leave":
            self._exit(node, binding)
        return str(self._counterpart(node, binding).owner_id)

    def _on_accept(self, node: _Node, envelope: FederationEnvelope) -> str:
        """组织这边：核邀请是自己签的、没过期，发信人是绑定里的成员，再建自己这一份。"""
        invite = wire.invite_from_wire(envelope.payload["invite"])
        binding = wire.binding_from_wire(envelope.payload["binding"])
        issued = node.invites.get(invite.invite_id)
        if issued is None or issued != invite:
            raise InviteExpired("这份邀请不是本组织签发的")
        if self._clock() >= invite.expires_at:
            raise InviteExpired("邀请已过期")
        if (binding.org_owner_id != node.owner_id or binding.role != "member"
                or binding.member_peer.public_key != envelope.sender_key
                or binding.binding_id != envelope.binding_id):
            raise BindingInactive("握手信里的绑定与发信人对不上")
        self._join(node, binding)
        return str(binding.member_owner_id)

    def _on_admin_binding(self, node: _Node, envelope: FederationEnvelope) -> str:
        """管理员这边：组织发来的管理员绑定，核发信人就是绑定里的组织，再建自己这一份。"""
        binding = wire.binding_from_wire(envelope.payload["binding"])
        if (binding.member_owner_id != node.owner_id or binding.role != "admin"
                or binding.org_peer.public_key != envelope.sender_key
                or binding.binding_id != envelope.binding_id):
            raise BindingInactive("管理员绑定与发信人对不上")
        self._join(node, binding)
        return str(binding.org_owner_id)

    def _join(self, node: _Node, binding: MembershipBinding) -> None:
        """在本节点记下绑定与一条 ``MemberJoined``。"""
        node.bindings[binding.binding_id] = binding
        node.record("federation.MemberJoined", MemberJoined(
            binding_id=binding.binding_id, org_owner_id=binding.org_owner_id,
            member_owner_id=binding.member_owner_id))

    def _exit(self, node: _Node, binding: MembershipBinding) -> MembershipBinding:
        """把本节点那一份绑定记为退出，记一条 ``MemberLeft``。"""
        left = replace(binding, state="exited", exited_at=self._clock())
        node.bindings[binding.binding_id] = left
        node.record("federation.MemberLeft", MemberLeft(
            binding_id=binding.binding_id, org_owner_id=binding.org_owner_id,
            member_owner_id=binding.member_owner_id))
        return left

    # ---- MembershipRegistry ----

    def _org_node(self, org_scope: Scope) -> _Node:
        """组织节点；不是组织主人抛 ``InvalidRequestError``。"""
        node = self._node(org_scope.owner_id)
        if node.kind != "organization":
            raise InvalidRequestError("只能在组织玄圃里调用")
        return node

    def _new_binding(self, org: PeerNode, member: PeerNode,
                     role: Literal["admin", "member"]) -> MembershipBinding:
        """造一条新的活跃绑定（成员隔间号随之生成）。"""
        return MembershipBinding(BindingId(f"bnd_{ULID()}"), org.owner_id, member.owner_id, role,
                                 org, member, "active", f"rlm_{ULID()}", self._clock())

    async def create_admin_binding(self, org_scope: Scope, *,
                                   admin_owner_id: OwnerId) -> MembershipBinding:
        """组织建管理员绑定，经 ``directory.sync`` 同步到管理员名下。"""
        node = self._org_node(org_scope)
        _, org_peer, _ = self._identity(node.owner_id)
        admin = self._node(admin_owner_id)
        if admin.kind != "person":
            raise InvalidRequestError("管理员必须是个人主人")
        binding = self._new_binding(org_peer, self._identity(admin_owner_id)[1], "admin")
        self._join(node, binding)
        self._deliver(node, binding, "directory.sync",
                      {"kind": "admin_binding", "binding": wire.binding_to_wire(binding)})
        return binding

    async def issue_invite(self, org_scope: Scope, *, ttl_hours: int = 72) -> OrgInvite:
        """组织签一份成员邀请。"""
        node = self._org_node(org_scope)
        if ttl_hours < 1:
            raise InvalidRequestError("邀请有效期至少 1 小时")
        _, org_peer, private_key = self._identity(node.owner_id)
        now = self._clock()
        unsigned = OrgInvite(f"inv_{ULID()}", org_peer, "member", now,
                             now + timedelta(hours=ttl_hours), "")
        invite = replace(unsigned, org_signature=wire.sign_bytes(
            private_key, wire.invite_signing_bytes(unsigned)))
        node.invites[invite.invite_id] = invite
        node.record("federation.InviteIssued", InviteIssued(
            invite_id=invite.invite_id, org_owner_id=node.owner_id, expires_at=invite.expires_at))
        return invite

    async def accept_invite(self, member_scope: Scope, invite: OrgInvite) -> MembershipBinding:
        """个人接受邀请：先验组织签名与有效期，再经 ``invite.accept`` 握手；组织拒收就撤回本方一份。"""
        node = self._node(member_scope.owner_id)
        if node.kind != "person":
            raise InvalidRequestError("只有个人主人能接受组织邀请")
        if not wire.verify_signature(invite.org_peer.public_key, wire.invite_signing_bytes(invite),
                                     invite.org_signature):
            raise FederationSignatureInvalid("邀请的组织签名验不过")
        if self._clock() >= invite.expires_at:
            raise InviteExpired("邀请已过期")
        if any(b.org_owner_id == invite.org_peer.owner_id and b.state == "active"
               for b in node.bindings.values()):
            raise ConflictError("已经是这家组织的成员")
        binding = self._new_binding(invite.org_peer, self._identity(node.owner_id)[1], "member")
        node.bindings[binding.binding_id] = binding
        payload = {"invite": wire.invite_to_wire(invite), "binding": wire.binding_to_wire(binding)}
        try:
            self._deliver(node, binding, "invite.accept", payload)
        except Exception:
            del node.bindings[binding.binding_id]
            raise
        node.record("federation.MemberJoined", MemberJoined(
            binding_id=binding.binding_id, org_owner_id=binding.org_owner_id,
            member_owner_id=binding.member_owner_id))
        return binding

    async def leave(self, scope: Scope, binding_id: BindingId, *,
                    reason: str = "") -> MembershipBinding:
        """退出：先经 ``member.leave`` 告知另一方，再把本方一份记为退出。"""
        node = self._node(scope.owner_id)
        binding = node.bindings.get(binding_id)
        if binding is None or binding.state != "active":
            raise BindingInactive(f"绑定 {binding_id} 不在或已退出")
        self._deliver(node, binding, "member.leave", {"reason": reason[:200]})
        return self._exit(node, binding)

    async def get_binding(self, scope: Scope, binding_id: BindingId) -> MembershipBinding | None:
        """本主人名下的一条绑定。"""
        return self._node(scope.owner_id).bindings.get(binding_id)

    async def list_bindings(self, scope: Scope, *,
                            state: Literal["active", "exited", "all"] = "active",
                            ) -> list[MembershipBinding]:
        """本主人名下的绑定，按加入时间排。"""
        items = self._node(scope.owner_id).bindings.values()
        chosen = [b for b in items if state == "all" or b.state == state]
        return sorted(chosen, key=lambda b: (b.joined_at, b.binding_id))
