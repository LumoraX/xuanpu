"""可靠发件箱真实现（O1，满足 ``FederationOutbox`` 端口）。

职责：
1. ``send``：按 ``idempotency_key`` 幂等去重；签名装封后将 ``federation.outbox`` 文档与
   ``federation.EnvelopeSent`` 事件同事务提交，随后立即尝试投递一次；
2. 瞬时失败（``FederationDeliveryError``）按指数退避排期重试，由后台工作者循环拉起；连续失败
   超过 ``outbox_max_retries`` 记为 ``unknown`` 并打错误日志，绝不静默丢弃；
3. 永久拒绝（验签失败、邀请过期/用尽、绑定不活跃、SSRF 地址拒绝）记为 ``failed`` 并原样抛出；
4. 附 ``send_handshake`` 供 ``MembershipRegistry.accept_invite`` 在提交本方绑定前同步完成握手。
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import anyio
from ulid import ULID

from server.kernel.errors import PlatformError
from server.kernel.federation import schemas, wire
from server.kernel.federation.events import EnvelopeSent
from server.kernel.federation.ports import (
    BindingId,
    BindingInactive,
    FederationEnvelope,
    FederationTopic,
    MembershipBinding,
)
from server.kernel.federation.store import (
    COLL_BINDING,
    COLL_OUTBOX,
    SYSTEM_LABEL,
    FederationDeliveryError,
    all_documents,
    counterpart_of,
    summary_for,
)
from server.kernel.scope import OwnerInactive
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from server.kernel.federation.identity_service import VaultFederationIdentity
    from server.kernel.federation.inbox import VerifiedInbox
    from server.kernel.federation.transport import PeerTransport
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Document, Storage

logger = logging.getLogger(__name__)

_MAX_BACKOFF_SECONDS = 300
_NONCE_SWEEP_INTERVAL_SECONDS = 3600


class ReliableOutbox:
    """满足 ``FederationOutbox`` 端口的真实现，带指数退避重试与后台投递工作者。"""

    def __init__(
        self,
        *,
        storage: Callable[[], Storage],
        identity: Callable[[], VaultFederationIdentity],
        transport: Callable[[], PeerTransport],
        issuer: Callable[[], ScopeIssuer],
        clock: Callable[[], datetime],
        max_retries: int = 5,
        inbox: Callable[[], VerifiedInbox] | None = None,
        poll_interval_seconds: float = 2.0,
    ) -> None:
        """注入存储、身份、传输、作用域签发器、时钟与最大重试次数。"""
        self._storage = storage
        self._identity = identity
        self._transport = transport
        self._issuer = issuer
        self._clock = clock
        self._max_retries = max_retries
        self._inbox = inbox
        self._poll_interval = poll_interval_seconds

    async def _find_by_idempotency_key(self, scope: Scope, key: str) -> Document | None:
        """按幂等键查找本主人已入队的发件箱文档。"""
        page = await self._storage().documents.query(
            scope, COLL_OUTBOX, where={"idempotency_key": key}, limit=1,
        )
        return page.items[0] if page.items else None

    async def _sign_envelope(
        self,
        scope: Scope,
        binding: MembershipBinding,
        topic: FederationTopic,
        payload: Mapping[str, Any],
    ) -> tuple[FederationEnvelope, str]:
        """校验载荷、拼装信封并用本主人私钥签名，交回 ``(envelope, endpoint)``。"""
        schemas.validate_payload(topic, payload)
        me = await self._identity().ensure_identity(scope)
        target = counterpart_of(scope.owner_id, binding)
        unsigned = FederationEnvelope(
            envelope_id=f"fenv_{ULID()}",
            binding_id=binding.binding_id,
            sender_key=me.public_key,
            recipient_key=target.public_key,
            topic=topic,
            payload=dict(payload),
            sent_at=self._clock(),
            nonce=secrets.token_hex(16),
            signature="",
        )
        signature = await self._identity().sign(scope, wire.envelope_signing_bytes(unsigned))
        return replace(unsigned, signature=signature), target.endpoint

    async def _enqueue(
        self,
        scope: Scope,
        envelope: FederationEnvelope,
        *,
        endpoint: str,
        idempotency_key: str,
    ) -> str:
        """同事务写 ``federation.outbox`` 与 ``federation.EnvelopeSent``，重复幂等键直接回旧号。"""
        now = self._clock()
        body: dict[str, Any] = {
            "envelope": wire.envelope_to_wire(envelope),
            "endpoint": endpoint,
            "idempotency_key": idempotency_key,
            "state": "pending",
            "attempts": 0,
            "next_attempt_at": now.isoformat(),
            "last_error": None,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
        event = EnvelopeSent(
            envelope_id=envelope.envelope_id,
            binding_id=str(envelope.binding_id),
            topic=envelope.topic,
            summary=summary_for("发出", envelope.topic),
        )
        async with self._storage().unit_of_work(scope) as uow:
            existing_page = await uow.documents.query(
                scope, COLL_OUTBOX, where={"idempotency_key": idempotency_key}, limit=1,
            )
            if existing_page.items:
                return existing_page.items[0].id
            await uow.documents.put(
                scope, COLL_OUTBOX, envelope.envelope_id, body,
                label=SYSTEM_LABEL, expected_version=None,
            )
            uow.events.append(
                "federation.EnvelopeSent", event.model_dump(mode="json"), label=SYSTEM_LABEL,
            )
        return envelope.envelope_id

    async def send(
        self,
        scope: Scope,
        binding_id: BindingId,
        *,
        topic: FederationTopic,
        payload: Mapping[str, Any],
        idempotency_key: str,
    ) -> str:
        """按绑定发信：幂等去重、落库并立即尝试投递，交回 ``envelope_id``。"""
        existing = await self._find_by_idempotency_key(scope, idempotency_key)
        if existing is not None:
            return existing.id
        doc = await self._storage().documents.get(scope, COLL_BINDING, str(binding_id))
        if doc is None:
            raise BindingInactive(f"绑定 {binding_id} 不存在")
        binding = wire.binding_from_wire(doc.body)
        if binding.state != "active":
            raise BindingInactive(f"绑定 {binding_id} 已退出")
        envelope, endpoint = await self._sign_envelope(scope, binding, topic, payload)
        envelope_id = await self._enqueue(
            scope, envelope, endpoint=endpoint, idempotency_key=idempotency_key,
        )
        if envelope_id == envelope.envelope_id:
            await self.deliver_one(scope, envelope_id, raise_transient=False)
        return envelope_id

    async def send_handshake(
        self,
        scope: Scope,
        binding: MembershipBinding,
        *,
        topic: FederationTopic,
        payload: Mapping[str, Any],
        idempotency_key: str,
    ) -> str:
        """同步握手投递（如 ``invite.accept``）：不要求绑定已落库，任何失败原样抛出。"""
        envelope, endpoint = await self._sign_envelope(scope, binding, topic, payload)
        envelope_id = await self._enqueue(
            scope, envelope, endpoint=endpoint, idempotency_key=idempotency_key,
        )
        await self.deliver_one(scope, envelope_id, raise_transient=True)
        return envelope_id

    async def deliver_one(
        self, scope: Scope, envelope_id: str, *, raise_transient: bool = False,
    ) -> str:
        """投递一条待发信封并更新其发件箱状态，交回最新状态（``delivered``/``pending``/``unknown``/``failed``）。"""
        doc = await self._storage().documents.get(scope, COLL_OUTBOX, envelope_id)
        if doc is None:
            return "missing"
        state = str(doc.body.get("state", ""))
        if state != "pending":
            return state
        envelope = wire.envelope_from_wire(doc.body["envelope"])
        endpoint = str(doc.body["endpoint"])
        attempts = int(doc.body.get("attempts", 0)) + 1
        try:
            await self._transport().deliver(endpoint, envelope)
        except FederationDeliveryError as exc:
            new_state = await self._record_transient_failure(
                scope, doc, attempts=attempts, error=str(exc),
            )
            if raise_transient:
                raise
            return new_state
        except PlatformError as exc:
            await self._update_outbox(
                scope, doc, state="failed", attempts=attempts, last_error=str(exc),
            )
            raise
        await self._update_outbox(
            scope, doc, state="delivered", attempts=attempts, last_error=None,
        )
        return "delivered"

    async def _record_transient_failure(
        self, scope: Scope, doc: Document, *, attempts: int, error: str,
    ) -> str:
        """记录一次瞬时失败：未超重试上限排指数退避，超上限记 ``unknown`` 并报错误日志。"""
        now = self._clock()
        if attempts > self._max_retries:
            logger.error(
                "互联发件箱投递超限记 unknown：owner=%s envelope=%s attempts=%d err=%s",
                scope.owner_id,
                doc.id,
                attempts,
                error,
            )
            await self._update_outbox(
                scope, doc, state="unknown", attempts=attempts, last_error=error,
            )
            return "unknown"
        delay = min(_MAX_BACKOFF_SECONDS, 2 ** (attempts - 1))
        next_at = (now + timedelta(seconds=delay)).isoformat()
        await self._update_outbox(
            scope, doc, state="pending", attempts=attempts, last_error=error,
            next_attempt_at=next_at,
        )
        return "pending"

    async def _update_outbox(
        self,
        scope: Scope,
        doc: Document,
        *,
        state: str,
        attempts: int,
        last_error: str | None,
        next_attempt_at: str | None = None,
    ) -> None:
        """按乐观锁更新发件箱文档状态；若并发已推进则忽略冲突。"""
        now_iso = self._clock().isoformat()
        updated = {
            **doc.body,
            "state": state,
            "attempts": attempts,
            "last_error": last_error,
            "updated_at": now_iso,
        }
        if next_attempt_at is not None:
            updated["next_attempt_at"] = next_attempt_at
        try:
            async with self._storage().unit_of_work(scope) as uow:
                await uow.documents.put(
                    scope, COLL_OUTBOX, doc.id, updated,
                    label=SYSTEM_LABEL, expected_version=doc.version,
                )
        except VersionConflict:
            return

    async def deliver_pending(self, scope: Scope) -> int:
        """扫描并投递本主人到点的待发信封，交回尝试投递的条数。"""
        now_iso = self._clock().isoformat()
        docs = await all_documents(
            self._storage().documents, scope, COLL_OUTBOX, where={"state": "pending"},
        )
        attempted = 0
        for doc in docs:
            due = str(doc.body.get("next_attempt_at") or "")
            if due and due > now_iso:
                continue
            attempted += 1
            try:
                await self.deliver_one(scope, doc.id, raise_transient=False)
            except PlatformError as exc:
                logger.warning(
                    "后台重投互联信封被对端永久拒绝：owner=%s envelope=%s code=%s",
                    scope.owner_id,
                    doc.id,
                    exc.code,
                )
        return attempted

    async def run_once(self, *, sweep_nonces: bool = False) -> int:
        """对全库全部活跃主人跑一轮待发投递（及可选的过期 ``nonce`` 清扫）。"""
        total = 0
        issuer = self._issuer()
        inbox = self._inbox() if (sweep_nonces and self._inbox is not None) else None
        async for owner_id in self._storage().owners():
            try:
                scope = await issuer.system(owner_id, actor_id="federation.outbox")
            except OwnerInactive:
                continue
            total += await self.deliver_pending(scope)
            if inbox is not None:
                await inbox.sweep_expired_nonces(scope)
        return total

    async def run_worker(self) -> None:
        """常驻后台工作者：定期重试待发信封并每小时清扫过期 ``nonce``（支持取消）。"""
        last_sweep = self._clock()
        while True:
            await anyio.sleep(self._poll_interval)
            now = self._clock()
            do_sweep = (now - last_sweep).total_seconds() >= _NONCE_SWEEP_INTERVAL_SECONDS
            await self.run_once(sweep_nonces=do_sweep)
            if do_sweep:
                last_sweep = now


__all__ = ["ReliableOutbox"]
