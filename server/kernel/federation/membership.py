"""成员绑定生命周期真实现（O1，满足 ``MembershipRegistry`` 端口）。

组织与个人各自只读写自己名下的 ``federation.invite`` 与 ``federation.binding`` 文档集合；
建管理员绑定经签名 ``directory.sync{kind:"admin_binding"}`` 同步，成员加入经签名 ``invite.accept``
握手，退出经签名 ``member.leave`` 通知，同机也不走数据库捷径。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.federation import schemas, wire
from server.kernel.federation.events import InviteIssued, MemberJoined, MemberLeft
from server.kernel.federation.ports import (
    BindingId,
    BindingInactive,
    FederationSignatureInvalid,
    InviteExpired,
    MembershipBinding,
    OrgInvite,
    PeerNode,
)
from server.kernel.federation.store import (
    COLL_BINDING,
    COLL_INVITE,
    SYSTEM_LABEL,
    all_documents,
)
from server.kernel.scope import Scope

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.federation.identity_service import VaultFederationIdentity
    from server.kernel.federation.outbox import ReliableOutbox
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import OwnerId, ScopeIssuer
    from server.kernel.storage.ports import Storage

MemberHook = Callable[[Scope, MembershipBinding], Awaitable[None]]
"""内核层成员变更回调钩子（严禁反向 import ``server.contexts.*``）。"""


class DocumentMembershipRegistry:
    """满足 ``MembershipRegistry`` 端口的真实现。"""

    def __init__(
        self,
        *,
        storage: Callable[[], Storage],
        identity: Callable[[], VaultFederationIdentity],
        outbox: Callable[[], ReliableOutbox],
        profiles: Callable[[], OwnerProfiles],
        issuer: Callable[[], ScopeIssuer],
        clock: Callable[[], datetime],
        default_invite_ttl_hours: int = 72,
        on_member_joined: MemberHook | None = None,
        on_member_left: MemberHook | None = None,
    ) -> None:
        """注入存储、身份、发件箱、资料、签发器、时钟与可选回调钩子。"""
        self._storage = storage
        self._identity = identity
        self._outbox = outbox
        self._profiles = profiles
        self._issuer = issuer
        self._clock = clock
        self._default_ttl = default_invite_ttl_hours
        self._on_joined = on_member_joined
        self._on_left = on_member_left

    async def _require_kind(self, scope: Scope, expected: Literal["person", "organization"],
                            message: str) -> None:
        """核对 ``scope`` 所属主人的类型，不符抛 ``InvalidRequestError``。"""
        profile = await self._profiles().profile(scope)
        if profile.kind != expected:
            raise InvalidRequestError(message)

    def _new_binding(
        self, org: PeerNode, member: PeerNode, role: Literal["admin", "member"],
    ) -> MembershipBinding:
        """生成一条新的活跃绑定（同步分配个人侧隔间号 ``rlm_`` + ULID）。"""
        return MembershipBinding(
            binding_id=BindingId(f"bnd_{ULID()}"),
            org_owner_id=org.owner_id,
            member_owner_id=member.owner_id,
            role=role,
            org_peer=org,
            member_peer=member,
            state="active",
            compartment_id=f"rlm_{ULID()}",
            joined_at=self._clock(),
        )

    async def create_admin_binding(
        self, org_scope: Scope, *, admin_owner_id: OwnerId,
    ) -> MembershipBinding:
        """组织创建时给唯一管理员建绑定，并经签名 ``directory.sync`` 同步到管理员名下。"""
        await self._require_kind(org_scope, "organization", "只能在组织玄圃里调用")
        org_peer = await self._identity().ensure_identity(org_scope)
        admin_scope = await self._issuer().system(admin_owner_id, actor_id="federation.registry")
        await self._require_kind(admin_scope, "person", "管理员必须是个人主人")
        admin_peer = await self._identity().ensure_identity(admin_scope)
        binding = self._new_binding(org_peer, admin_peer, "admin")
        joined = MemberJoined(
            binding_id=str(binding.binding_id),
            org_owner_id=str(binding.org_owner_id),
            member_owner_id=str(binding.member_owner_id),
        )
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, COLL_BINDING, str(binding.binding_id), wire.binding_to_wire(binding),
                label=SYSTEM_LABEL, expected_version=None,
            )
            uow.events.append(
                "federation.MemberJoined", joined.model_dump(mode="json"), label=SYSTEM_LABEL,
            )
        await self._outbox().send(
            org_scope,
            binding.binding_id,
            topic="directory.sync",
            payload={"kind": "admin_binding", "binding": wire.binding_to_wire(binding)},
            idempotency_key=f"admin_binding:{binding.binding_id}",
        )
        return binding

    async def issue_invite(
        self, org_scope: Scope, *, ttl_hours: int | None = None, max_uses: int = 1,
    ) -> OrgInvite:
        """组织签发带有效期与限次（默认 1 次）的签名入伙邀请。"""
        await self._require_kind(org_scope, "organization", "只能在组织玄圃里调用")
        hours = self._default_ttl if ttl_hours is None else ttl_hours
        if hours < 1:
            raise InvalidRequestError("邀请有效期至少 1 小时")
        if max_uses < 1 or max_uses > 20:
            raise InvalidRequestError("邀请可用次数必须在 1 到 20 之间")
        org_peer = await self._identity().ensure_identity(org_scope)
        now = self._clock()
        unsigned = OrgInvite(
            invite_id=f"inv_{ULID()}",
            org_peer=org_peer,
            role="member",
            issued_at=now,
            expires_at=now + timedelta(hours=hours),
            org_signature="",
        )
        sig = await self._identity().sign(org_scope, wire.invite_signing_bytes(unsigned))
        invite = replace(unsigned, org_signature=sig)
        schemas.validate_invite_wire(wire.invite_to_wire(invite))
        issued_event = InviteIssued(
            invite_id=invite.invite_id,
            org_owner_id=str(org_scope.owner_id),
            expires_at=invite.expires_at,
        )
        doc_body: dict[str, Any] = {
            "invite": wire.invite_to_wire(invite),
            "expires_at": invite.expires_at.isoformat(),
            "max_uses": max_uses,
            "uses": 0,
            "revoked": False,
        }
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, COLL_INVITE, invite.invite_id, doc_body,
                label=SYSTEM_LABEL, expected_version=None,
            )
            uow.events.append(
                "federation.InviteIssued",
                issued_event.model_dump(mode="json"),
                label=SYSTEM_LABEL,
            )
        return invite

    async def revoke_invite(self, org_scope: Scope, invite_id: str) -> dict[str, Any]:
        """撤回组织签发的邀请，撤回后不可再被接受。"""
        await self._require_kind(org_scope, "organization", "只能在组织玄圃里调用")
        doc = await self._storage().documents.get(org_scope, COLL_INVITE, invite_id)
        if doc is None:
            raise NotFoundError(f"邀请 {invite_id} 不存在")
        updated = {**doc.body, "revoked": True}
        async with self._storage().unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, COLL_INVITE, invite_id, updated,
                label=SYSTEM_LABEL, expected_version=doc.version,
            )
        return updated

    async def list_invites(
        self, org_scope: Scope, *, include_expired: bool = False,
    ) -> list[dict[str, Any]]:
        """列出组织名下签发的邀请。"""
        await self._require_kind(org_scope, "organization", "只能在组织玄圃里调用")
        docs = await all_documents(self._storage().documents, org_scope, COLL_INVITE)
        now = self._clock()
        results: list[dict[str, Any]] = []
        for doc in docs:
            invite = wire.invite_from_wire(doc.body["invite"])
            expired = now >= invite.expires_at
            revoked = bool(doc.body.get("revoked"))
            if not include_expired and (expired or revoked):
                continue
            results.append({
                "invite": doc.body["invite"],
                "uses": int(doc.body.get("uses", 0)),
                "max_uses": int(doc.body.get("max_uses", 1)),
                "revoked": revoked,
                "expired": expired,
            })
        return sorted(results, key=lambda item: str(item["invite"]["issued_at"]))

    async def accept_invite(self, member_scope: Scope, invite: OrgInvite) -> MembershipBinding:
        """个人主人验签接受组织邀请，经 ``invite.accept`` 同步握手成功后落本方绑定。"""
        await self._require_kind(member_scope, "person", "只有个人主人能接受组织邀请")
        if not wire.verify_signature(
            invite.org_peer.public_key, wire.invite_signing_bytes(invite), invite.org_signature,
        ):
            raise FederationSignatureInvalid("邀请的组织签名验不过")
        if self._clock() >= invite.expires_at:
            raise InviteExpired("邀请已过期")
        active = await self.list_bindings(member_scope, state="active")
        if any(b.org_owner_id == invite.org_peer.owner_id for b in active):
            raise ConflictError("已经是这家组织的成员")
        member_peer = await self._identity().ensure_identity(member_scope)
        binding = self._new_binding(invite.org_peer, member_peer, "member")
        payload = {"invite": wire.invite_to_wire(invite), "binding": wire.binding_to_wire(binding)}
        await self._outbox().send_handshake(
            member_scope,
            binding,
            topic="invite.accept",
            payload=payload,
            idempotency_key=f"accept:{invite.invite_id}:{member_scope.owner_id}",
        )
        joined = MemberJoined(
            binding_id=str(binding.binding_id),
            org_owner_id=str(binding.org_owner_id),
            member_owner_id=str(binding.member_owner_id),
        )
        async with self._storage().unit_of_work(member_scope) as uow:
            await uow.documents.put(
                member_scope, COLL_BINDING, str(binding.binding_id), wire.binding_to_wire(binding),
                label=SYSTEM_LABEL, expected_version=None,
            )
            uow.events.append(
                "federation.MemberJoined", joined.model_dump(mode="json"), label=SYSTEM_LABEL,
            )
        if self._on_joined is not None:
            await self._on_joined(member_scope, binding)
        return binding

    async def leave(
        self, scope: Scope, binding_id: BindingId, *, reason: str = "",
    ) -> MembershipBinding:
        """退出绑定：先经 ``member.leave`` 通知另一方（离线时后台重试），再把本方置 ``exited``。"""
        doc = await self._storage().documents.get(scope, COLL_BINDING, str(binding_id))
        if doc is None:
            raise BindingInactive(f"绑定 {binding_id} 不存在")
        binding = wire.binding_from_wire(doc.body)
        if binding.state != "active":
            raise BindingInactive(f"绑定 {binding_id} 已退出")
        await self._outbox().send(
            scope,
            binding_id,
            topic="member.leave",
            payload={"reason": reason[:200]},
            idempotency_key=f"leave:{binding_id}:{scope.owner_id}",
        )
        exited = replace(binding, state="exited", exited_at=self._clock())
        left_event = MemberLeft(
            binding_id=str(exited.binding_id),
            org_owner_id=str(exited.org_owner_id),
            member_owner_id=str(exited.member_owner_id),
        )
        fresh = await self._storage().documents.get(scope, COLL_BINDING, str(binding_id))
        version = fresh.version if fresh is not None else doc.version
        async with self._storage().unit_of_work(scope) as uow:
            await uow.documents.put(
                scope, COLL_BINDING, str(exited.binding_id), wire.binding_to_wire(exited),
                label=SYSTEM_LABEL, expected_version=version,
            )
            uow.events.append(
                "federation.MemberLeft", left_event.model_dump(mode="json"), label=SYSTEM_LABEL,
            )
        if self._on_left is not None:
            await self._on_left(scope, exited)
        return exited

    async def get_binding(self, scope: Scope, binding_id: BindingId) -> MembershipBinding | None:
        """读取本主人名下的一条绑定；不存在或属于别的主人交回 ``None``。"""
        doc = await self._storage().documents.get(scope, COLL_BINDING, str(binding_id))
        if doc is None:
            return None
        return wire.binding_from_wire(doc.body)

    async def list_bindings(
        self, scope: Scope, *, state: Literal["active", "exited", "all"] = "active",
    ) -> list[MembershipBinding]:
        """列出本主人名下的绑定，按加入时间与绑定号升序。"""
        where = None if state == "all" else {"state": state}
        docs = await all_documents(self._storage().documents, scope, COLL_BINDING, where=where)
        bindings = [wire.binding_from_wire(doc.body) for doc in docs]
        return sorted(bindings, key=lambda b: (b.joined_at, str(b.binding_id)))


__all__ = ["DocumentMembershipRegistry", "MemberHook"]
