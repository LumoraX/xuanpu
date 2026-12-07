"""幂等验签收件箱真实现（O1，满足 ``FederationInbox`` 端口）。

收件顺序（W4-0 契约稿第 5 节与第 14 节）：
1. 按 ``recipient_key`` 定位本机收件主人（找不到抛 404）；
2. Ed25519 验签（不通过记结构化安全警告并抛 401 ``federation_signature_invalid``，绝不落业务数据）；
3. 用接收方自己的 ``ScopeIssuer.system(target_owner_id, actor_id="federation.inbox")`` 开独立事务
   （``assignment.dispatch`` 换 ``Actor("butler", "butler")`` 以进舞台，见 W4-0 第 14 节）；
4. ``envelope_id`` 幂等检查（重投直接交回同号，不重投事件）；
5. ``sent_at`` 时间窗（±``replay_window_seconds``）与 ``nonce`` 防重放检查（违例抛 401）；
6. 校验信封与主题载荷 JSON Schema（``spec/federation/v1/``）；
7. 核绑定状态与发信人公钥（``invite.accept`` 与 ``admin_binding`` 建新绑定；``member.leave`` 同步转
   ``exited``；退出过渡期允许收一次 ``cache.purge_request``，其余一律抛 403 ``binding_inactive``）；
8. 写 ``federation.inbox_message``（成员侧打组织隔间 + ``external`` 标签）并投 ``EnvelopeReceived``。
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.federation import schemas, wire
from server.kernel.federation.events import EnvelopeReceived, MemberJoined, MemberLeft
from server.kernel.federation.ports import (
    BindingInactive,
    FederationEnvelope,
    FederationSignatureInvalid,
    InviteExpired,
    MembershipBinding,
    ReplayDetected,
)
from server.kernel.federation.store import (
    COLL_BINDING,
    COLL_INBOX,
    COLL_INVITE,
    COLL_NONCE,
    SYSTEM_LABEL,
    InviteConsumed,
    all_documents,
    counterpart_of,
    summary_for,
)
from server.kernel.scope import Actor, Compartment, Label, OwnerId, OwnerInactive
from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.federation.identity_service import VaultFederationIdentity
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage, UnitOfWork

logger = logging.getLogger(__name__)


class VerifiedInbox:
    """满足 ``FederationInbox`` 端口的真实现，另提供 ``receive_raw`` 与过期 ``nonce`` 清扫。"""

    def __init__(
        self,
        *,
        storage: Callable[[], Storage],
        identity: Callable[[], VaultFederationIdentity],
        issuer: Callable[[], ScopeIssuer],
        clock: Callable[[], datetime],
        replay_window_seconds: int = 300,
    ) -> None:
        """注入存储、本机身份解析、作用域签发器、时钟与重放时间窗。"""
        self._storage = storage
        self._identity = identity
        self._issuer = issuer
        self._clock = clock
        self._window = timedelta(seconds=replay_window_seconds)

    async def receive_raw(
        self, raw_bytes: bytes, expected_owner_id: OwnerId | None = None,
    ) -> str:
        """从原始 UTF-8 JSON 字节解码并收下信封（供 Loopback 与 ``POST /v2/federation/inbox`` 调用）。"""
        try:
            data = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InvalidRequestError(f"互联信封不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise InvalidRequestError("互联信封顶层必须是 JSON 对象")
        try:
            envelope = wire.envelope_from_wire(data)
        except (KeyError, ValueError, TypeError) as exc:
            raise InvalidRequestError(f"互联信封字段不合法：{exc}") from exc
        return await self._receive(envelope, expected_owner_id=expected_owner_id)

    async def receive(self, envelope: FederationEnvelope) -> str:
        """满足冻结端口 ``FederationInbox.receive``：验签、防重放、核绑定并投事件。"""
        return await self._receive(envelope, expected_owner_id=None)

    async def _resolve_recipient(
        self, recipient_key: str, expected_owner_id: OwnerId | None,
    ) -> OwnerId:
        """按收件公钥定位本机收件主人；与预期不符或查不到抛 ``NotFoundError``。"""
        owner_id = await self._identity().find_owner_by_public_key(recipient_key)
        if owner_id is None:
            raise NotFoundError("本机没有这个收件玄圃")
        if expected_owner_id is not None and owner_id != expected_owner_id:
            raise NotFoundError("收件公钥与目标玄圃不匹配")
        return owner_id

    async def _recipient_scope(self, owner_id: OwnerId, envelope: FederationEnvelope) -> Scope:
        """为收件主人签发系统作用域；组织交办用管家执行者以便进舞台（W4-0 第 14 节）。"""
        try:
            base = await self._issuer().system(owner_id, actor_id="federation.inbox")
        except OwnerInactive as exc:
            self._identity().evict_owner(owner_id)
            raise NotFoundError("收件玄圃已不可用") from exc
        if envelope.topic == "assignment.dispatch":
            return base.as_actor(Actor("butler", "butler"))
        return base

    async def _receive(
        self, envelope: FederationEnvelope, *, expected_owner_id: OwnerId | None,
    ) -> str:
        """完整收件流水线：定位 → 验签 → 独立事务内幂等/重放/Schema/绑定 → 落库投事件。"""
        owner_id = await self._resolve_recipient(envelope.recipient_key, expected_owner_id)
        if not wire.verify_signature(
            envelope.sender_key, wire.envelope_signing_bytes(envelope), envelope.signature,
        ):
            logger.warning(
                "互联收件箱验签失败：recipient=%s binding=%s topic=%s",
                owner_id,
                envelope.binding_id,
                envelope.topic,
            )
            raise FederationSignatureInvalid("信封签名验不过")
        scope = await self._recipient_scope(owner_id, envelope)
        async with self._storage().unit_of_work(scope) as uow:
            existing = await uow.documents.get(scope, COLL_INBOX, envelope.envelope_id)
            if existing is not None:
                return envelope.envelope_id
            now = self._clock()
            await self._check_replay_and_reserve_nonce(uow, scope, envelope, now)
            schemas.validate_envelope_wire(wire.envelope_to_wire(envelope))
            schemas.validate_payload(envelope.topic, envelope.payload)
            sender_owner_id, binding = await self._handle_topic(uow, scope, envelope, now)
            msg_label = _inbox_label(owner_id, binding)
            inbox_body = {
                **wire.envelope_to_wire(envelope),
                "sender_owner_id": sender_owner_id,
                "received_at": now.isoformat(),
            }
            await uow.documents.put(
                scope, COLL_INBOX, envelope.envelope_id, inbox_body,
                label=msg_label, expected_version=None,
            )
            received = EnvelopeReceived(
                envelope_id=envelope.envelope_id,
                binding_id=str(envelope.binding_id),
                topic=envelope.topic,
                sender_owner_id=sender_owner_id,
                summary=summary_for("收到", envelope.topic),
            )
            uow.events.append(
                "federation.EnvelopeReceived",
                received.model_dump(mode="json"),
                label=msg_label,
            )
        return envelope.envelope_id

    async def _check_replay_and_reserve_nonce(
        self, uow: UnitOfWork, scope: Scope, envelope: FederationEnvelope, now: datetime,
    ) -> None:
        """检查时间戳窗口并在本事务内原子占住 ``nonce``，重放一律抛 ``ReplayDetected``。"""
        if abs(now - envelope.sent_at) > self._window:
            logger.warning(
                "互联信封超出重放时间窗：recipient=%s binding=%s",
                scope.owner_id,
                envelope.binding_id,
            )
            raise ReplayDetected("信封的发出时间不在时间窗内")
        nonce_id = f"{wire.peer_id_for(envelope.sender_key)}:{envelope.nonce}"
        if await uow.documents.get(scope, COLL_NONCE, nonce_id) is not None:
            logger.warning(
                "互联收件箱检测到重复 nonce：recipient=%s binding=%s",
                scope.owner_id,
                envelope.binding_id,
            )
            raise ReplayDetected("信封的 nonce 已经收过")
        nonce_body = {
            "envelope_id": envelope.envelope_id,
            "sender_key": envelope.sender_key,
            "expires_at": (now + self._window * 2).isoformat(),
        }
        try:
            await uow.documents.put(
                scope, COLL_NONCE, nonce_id, nonce_body, label=SYSTEM_LABEL, expected_version=None,
            )
        except VersionConflict as exc:
            raise ReplayDetected("信封的 nonce 已经收过") from exc

    async def _handle_topic(
        self, uow: UnitOfWork, scope: Scope, envelope: FederationEnvelope, now: datetime,
    ) -> tuple[str, MembershipBinding]:
        """按信封主题核对或更新绑定，交回 ``(sender_owner_id, binding)``。"""
        if envelope.topic == "invite.accept":
            return await self._on_invite_accept(uow, scope, envelope, now)
        if envelope.topic == "directory.sync" and envelope.payload.get("kind") == "admin_binding":
            return await self._on_admin_binding(uow, scope, envelope)
        return await self._on_existing_binding(uow, scope, envelope, now)

    async def _on_invite_accept(
        self, uow: UnitOfWork, scope: Scope, envelope: FederationEnvelope, now: datetime,
    ) -> tuple[str, MembershipBinding]:
        """组织侧处理 ``invite.accept``：核邀请未过期/未用尽、核签名、建组织一份绑定。"""
        invite = wire.invite_from_wire(envelope.payload["invite"])
        binding = wire.binding_from_wire(envelope.payload["binding"])
        invite_doc = await uow.documents.get(scope, COLL_INVITE, invite.invite_id)
        if invite_doc is None or bool(invite_doc.body.get("revoked")):
            raise InviteExpired("这份邀请不是本组织签发的或已撤回")
        stored_invite = wire.invite_from_wire(invite_doc.body["invite"])
        if stored_invite != invite:
            raise InviteExpired("这份邀请与本组织签发的不一致")
        if now >= invite.expires_at:
            raise InviteExpired("邀请已过期")
        uses = int(invite_doc.body.get("uses", 0))
        max_uses = int(invite_doc.body.get("max_uses", 1))
        if uses >= max_uses:
            raise InviteConsumed("这份邀请已用尽")
        if (
            binding.org_owner_id != scope.owner_id
            or binding.role != "member"
            or binding.state != "active"
            or binding.member_peer.public_key != envelope.sender_key
            or binding.binding_id != envelope.binding_id
        ):
            raise BindingInactive("握手信里的绑定与发信人对不上")
        await self._ensure_member_not_active(uow, scope, binding.member_owner_id)
        updated_invite = {**invite_doc.body, "uses": uses + 1}
        await uow.documents.put(
            scope, COLL_INVITE, invite.invite_id, updated_invite,
            label=SYSTEM_LABEL, expected_version=invite_doc.version,
        )
        await _save_new_binding(uow, scope, binding)
        return str(binding.member_owner_id), binding

    async def _ensure_member_not_active(
        self, uow: UnitOfWork, scope: Scope, member_owner_id: OwnerId,
    ) -> None:
        """同一成员在组织内不能重复持有两条活跃绑定。"""
        docs = await all_documents(
            uow.documents, scope, COLL_BINDING,
            where={"member_owner_id": str(member_owner_id), "state": "active"},
        )
        if docs:
            raise ConflictError("该成员已是本组织的活跃成员")

    async def _on_admin_binding(
        self, uow: UnitOfWork, scope: Scope, envelope: FederationEnvelope,
    ) -> tuple[str, MembershipBinding]:
        """管理员侧处理组织发来的 ``admin_binding``：核发信人公钥后写自己这一份。"""
        binding = wire.binding_from_wire(envelope.payload["binding"])
        if (
            binding.member_owner_id != scope.owner_id
            or binding.role != "admin"
            or binding.state != "active"
            or binding.org_peer.public_key != envelope.sender_key
            or binding.binding_id != envelope.binding_id
        ):
            raise BindingInactive("管理员绑定与发信人对不上")
        await _save_new_binding(uow, scope, binding)
        return str(binding.org_owner_id), binding

    async def _on_existing_binding(
        self, uow: UnitOfWork, scope: Scope, envelope: FederationEnvelope, now: datetime,
    ) -> tuple[str, MembershipBinding]:
        """已有绑定的业务与退出主题处理。"""
        doc = await uow.documents.get(scope, COLL_BINDING, str(envelope.binding_id))
        if doc is None:
            raise BindingInactive(f"绑定 {envelope.binding_id} 不存在")
        binding = wire.binding_from_wire(doc.body)
        peer = counterpart_of(scope.owner_id, binding)
        if peer.public_key != envelope.sender_key:
            logger.warning(
                "互联信封发信人公钥与绑定不符：recipient=%s binding=%s",
                scope.owner_id,
                envelope.binding_id,
            )
            raise BindingInactive(f"绑定 {envelope.binding_id} 的发信人不匹配")
        if binding.state == "active":
            if envelope.topic == "member.leave":
                binding = await _mark_binding_exited(uow, scope, doc.version, doc.body, binding, now)
            return str(peer.owner_id), binding
        # 绑定已退出：只许在退出过渡期收一次 cache.purge_request 或重发的 member.leave
        if envelope.topic == "cache.purge_request" and not doc.body.get("purge_received"):
            updated = {**doc.body, "purge_received": True}
            await uow.documents.put(
                scope, COLL_BINDING, str(binding.binding_id), updated,
                label=SYSTEM_LABEL, expected_version=doc.version,
            )
            return str(peer.owner_id), binding
        if envelope.topic == "member.leave" and not doc.body.get("leave_received"):
            updated = {**doc.body, "leave_received": True}
            await uow.documents.put(
                scope, COLL_BINDING, str(binding.binding_id), updated,
                label=SYSTEM_LABEL, expected_version=doc.version,
            )
            return str(peer.owner_id), binding
        raise BindingInactive(f"绑定 {envelope.binding_id} 已退出，拒收 {envelope.topic}")

    async def sweep_expired_nonces(self, scope: Scope) -> int:
        """清扫本主人已超过 2 倍时间窗的 ``federation.nonce`` 文档，交回删除条数。"""
        cutoff = self._clock().isoformat()
        expired = await all_documents(
            self._storage().documents, scope, COLL_NONCE,
            where={"expires_at": {"$lt": cutoff}},
        )
        if not expired:
            return 0
        deleted = 0
        async with self._storage().unit_of_work(scope) as uow:
            for doc in expired:
                try:
                    await uow.documents.delete(scope, COLL_NONCE, doc.id, expected_version=doc.version)
                    deleted += 1
                except (NotFound, VersionConflict):
                    continue
        return deleted


def _inbox_label(owner_id: OwnerId, binding: MembershipBinding) -> Label:
    """收件箱文档标签：成员侧落对应组织隔间、组织侧落私人隔间，均标 ``external``。"""
    if owner_id == binding.member_owner_id and binding.compartment_id:
        return Label(Compartment("realm", binding.compartment_id), "external")
    return Label(Compartment.private(), "external")


async def _save_new_binding(
    uow: UnitOfWork, scope: Scope, binding: MembershipBinding,
) -> None:
    """在本主人名下写入新建绑定并投 ``federation.MemberJoined``。"""
    await uow.documents.put(
        scope, COLL_BINDING, str(binding.binding_id), wire.binding_to_wire(binding),
        label=SYSTEM_LABEL, expected_version=None,
    )
    joined = MemberJoined(
        binding_id=str(binding.binding_id),
        org_owner_id=str(binding.org_owner_id),
        member_owner_id=str(binding.member_owner_id),
    )
    uow.events.append("federation.MemberJoined", joined.model_dump(mode="json"), label=SYSTEM_LABEL)


async def _mark_binding_exited(
    uow: UnitOfWork,
    scope: Scope,
    version: int,
    raw_body: dict[str, Any],
    binding: MembershipBinding,
    now: datetime,
) -> MembershipBinding:
    """把本方绑定置为 ``exited`` 并投 ``federation.MemberLeft``。"""
    exited = replace(binding, state="exited", exited_at=now)
    body = {**raw_body, **wire.binding_to_wire(exited), "leave_received": True}
    await uow.documents.put(
        scope, COLL_BINDING, str(exited.binding_id), body,
        label=SYSTEM_LABEL, expected_version=version,
    )
    left = MemberLeft(
        binding_id=str(exited.binding_id),
        org_owner_id=str(exited.org_owner_id),
        member_owner_id=str(exited.member_owner_id),
    )
    uow.events.append("federation.MemberLeft", left.model_dump(mode="json"), label=SYSTEM_LABEL)
    return exited


__all__ = ["VerifiedInbox"]
