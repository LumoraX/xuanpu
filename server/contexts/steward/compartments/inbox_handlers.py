"""成员侧互联事件处理器（O3）：订阅 ``federation.MemberJoined`` 与 ``federation.EnvelopeReceived``。

- ``federation.MemberJoined``：当本主人是成员侧（``owner_id == member_owner_id``）时，自动按绑定的
  ``compartment_id`` 与组织名开启对应组织隔间（幂等，已开着不报错）；
- ``federation.EnvelopeReceived``：按主题分发：
  - ``assignment.dispatch``：在该组织隔间内开一件带组织标签的委托，并在对话中写入 ``OrgItemCard``；
    若组织开放远端组织匠人，记录引用以便办活时优先调组织匠人（不消耗成员自己的模型额度）；
  - ``approval.request``：在成员侧写入待拍板项与 ``OrgItemCard(item_kind="approval")``，并通知主人；
    成员拍板回传 ``approval.decision`` 仅含固定结构化字段，绝不暴露成员私人隔间上下文；
  - ``cache.purge_request`` / ``member.leave``：触发 ``exit_compartment(..., purge_cache=True)``，
    本地清零组织缓存并保留本人笔记。
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from ulid import ULID

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.domain.messages import Message, OrgItemCard
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.federation.ports import BindingId
from server.kernel.notify.ports import Notification
from server.kernel.scope import Label, OwnerId, OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.contexts.governance.compartments_api import CompartmentRecord, CompartmentsApi
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.commission.api import CommissionApi
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.federation.ports import FederationOutbox, MembershipRegistry
    from server.kernel.notify.ports import Notifier
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

JOINED_HANDLER = "steward.compartments.member_joined"
ENVELOPE_HANDLER = "steward.compartments.inbox"

INBOX_COLLECTION = "federation.inbox_message"
"""互联收件箱存详细载荷的文档集合（W4-0 契约稿第 5、10.3 节）。"""

_SYSTEM_ACTOR = "steward.compartments"


def _parse_optional_dt(raw: Any) -> datetime | None:
    """可选 ISO 时间字符串解析。"""
    if isinstance(raw, str) and raw.strip():
        return datetime.fromisoformat(raw)
    return None


class CompartmentInboxHandlers:
    """成员侧组织互联事件订阅处理器。"""

    def __init__(
        self,
        *,
        compartments: Callable[[], CompartmentsApi],
        registry: Callable[[], MembershipRegistry | None],
        outbox: Callable[[], FederationOutbox | None],
        storage: Callable[[], Storage],
        issuer: Callable[[], ScopeIssuer],
        commission: Callable[[], CommissionApi],
        docs: Callable[[], StewardDocuments],
        notifier: Callable[[], Notifier | None],
        clock: Callable[[], datetime],
    ) -> None:
        """注入各公开端口（延迟取）。"""
        self._compartments = compartments
        self._registry = registry
        self._outbox = outbox
        self._storage = storage
        self._issuer = issuer
        self._commission = commission
        self._docs = docs
        self._notifier = notifier
        self._clock = clock

    async def _system_scope(
        self,
        owner_id: OwnerId,
        *,
        compartment_realm_id: str | None = None,
    ) -> Scope | None:
        """按主人签发系统作用域；主人已注销等不可用时交回 ``None``。"""
        from server.kernel.scope import Compartment

        comp = (
            Compartment.private()
            if compartment_realm_id is None
            else Compartment("realm", compartment_realm_id)
        )
        try:
            return await self._issuer().system(
                owner_id, actor_id=_SYSTEM_ACTOR, compartment=comp
            )
        except OwnerInactive:
            return None

    async def on_member_joined(self, envelope: EventEnvelope) -> None:
        """收到 ``federation.MemberJoined``：个人成员侧自动为组织开启对应隔间。"""
        payload = envelope.payload
        member_id = str(payload.get("member_owner_id", ""))
        if not member_id or str(envelope.owner_id) != member_id:
            return
        binding_raw = str(payload.get("binding_id", ""))
        org_raw = str(payload.get("org_owner_id", ""))
        if not binding_raw or not org_raw:
            return
        scope = await self._system_scope(OwnerId(member_id))
        if scope is None:
            return
        reg = self._registry()
        realm_id = f"org_{org_raw}"
        display_name = org_raw
        if reg is not None:
            binding = await reg.get_binding(scope, BindingId(binding_raw))
            if binding is not None:
                realm_id = binding.compartment_id or realm_id
                display_name = binding.org_peer.display_name or display_name
        try:
            await self._compartments().open_compartment(
                scope,
                realm_id=realm_id,
                display_name=display_name,
                kind="organization",
                binding_id=BindingId(binding_raw),
                org_owner_id=OwnerId(org_raw),
            )
        except ConflictError:
            return

    async def on_envelope_received(self, envelope: EventEnvelope) -> None:
        """收到 ``federation.EnvelopeReceived``：按主题分发交办、拍板与清缓存请求。"""
        ev = envelope.payload
        topic = str(ev.get("topic", ""))
        if topic not in (
            "assignment.dispatch",
            "approval.request",
            "cache.purge_request",
            "member.leave",
        ):
            return
        scope = await self._system_scope(envelope.owner_id)
        if scope is None:
            return
        binding_raw = str(ev.get("binding_id", ""))
        envelope_id = str(ev.get("envelope_id", ""))
        if not binding_raw:
            return
        body = await self._load_inbox_payload(scope, envelope_id, ev)
        await self.handle_topic(
            scope,
            binding_id=BindingId(binding_raw),
            topic=topic,
            envelope_id=envelope_id or f"fenv_{ULID()}",
            payload=body,
        )

    async def _load_inbox_payload(
        self,
        scope: Scope,
        envelope_id: str,
        fallback: Mapping[str, Any],
    ) -> dict[str, Any]:
        """从接收方 ``federation.inbox_message`` 读取信封载荷；无文档时退回事件摘要。"""
        if envelope_id:
            doc = await self._storage().documents.get(scope, INBOX_COLLECTION, envelope_id)
            if doc is not None:
                inner = doc.body.get("payload")
                if isinstance(inner, dict):
                    return dict(inner)
                return dict(doc.body)
        return dict(fallback)

    async def _find_compartment(
        self,
        scope: Scope,
        binding_id: BindingId,
    ) -> CompartmentRecord | None:
        """按 ``binding_id`` 找对应隔间记录（含已退出，供清理与退出幂等检查）。"""
        records = await self._compartments().list_compartments(scope, include_exited=True)
        for state in ("active", "exited"):
            for rec in records:
                if rec.binding_id == binding_id and rec.state == state:
                    return rec
        return None

    async def handle_topic(
        self,
        scope: Scope,
        *,
        binding_id: BindingId,
        topic: str,
        envelope_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        """按主题处理单封组织发来的信封载荷（也供集成测试直调验证）。"""
        rec = await self._find_compartment(scope, binding_id)
        if rec is None:
            return
        if topic in ("cache.purge_request", "member.leave"):
            await self._handle_exit_or_purge(scope, rec)
            return
        if rec.state != "active":
            return
        if topic == "assignment.dispatch":
            await self._handle_assignment_dispatch(scope, rec, envelope_id, payload)
        elif topic == "approval.request":
            await self._handle_approval_request(scope, rec, envelope_id, payload)

    async def _handle_exit_or_purge(
        self,
        scope: Scope,
        rec: CompartmentRecord,
    ) -> None:
        """收到 ``cache.purge_request`` 或 ``member.leave``：触发退出并清工作缓存。"""
        if rec.state == "exited" or rec.compartment.realm_id is None:
            return
        try:
            await self._compartments().exit_compartment(
                scope, rec.compartment.realm_id, purge_cache=True
            )
        except (ConflictError, NotFoundError):
            return

    async def _handle_assignment_dispatch(
        self,
        scope: Scope,
        rec: CompartmentRecord,
        envelope_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        """组织交办进入成员隔间：开带组织标签的委托并在对话里记一张 ``OrgItemCard``。"""
        assignment_id = str(payload.get("assignment_id") or f"asg_{ULID()}")
        brief = str(payload.get("brief") or payload.get("summary") or "组织交办").strip()[:200]
        seat_name_raw = payload.get("seat_name")
        seat_name = str(seat_name_raw) if isinstance(seat_name_raw, str) and seat_name_raw else None
        due_at = _parse_optional_dt(payload.get("due_at"))
        comp_scope = await self._system_scope(
            scope.owner_id, compartment_realm_id=rec.compartment.realm_id
        )
        if comp_scope is None:
            return
        commission = await self._commission().open(
            comp_scope.as_actor(BUTLER),
            brief,
            source_message_id=f"fed:{envelope_id}",
        )
        card = OrgItemCard(
            item_kind="assignment",
            ref_id=assignment_id,
            org_name=rec.display_name,
            seat_name=seat_name,
            summary=brief,
            due_at=due_at,
            state="dispatched",
        )
        msg = Message(
            id=f"msg_{ULID()}",
            role="butler",
            text=f"收到来自「{rec.display_name}」的组织交办：{brief}",
            at=self._clock(),
            attachments=(),
            commission_ids=(commission.id,),
            cards=(card,),
            label=Label(rec.compartment, "verified"),
            n=0,
            proactive=True,
        )
        await self._docs().append_message(comp_scope, msg)

    async def _handle_approval_request(
        self,
        scope: Scope,
        rec: CompartmentRecord,
        envelope_id: str,
        payload: Mapping[str, Any],
    ) -> None:
        """组织拍板请求进入成员侧：记一张 ``OrgItemCard(item_kind="approval")`` 并提醒主人。"""
        approval_id = str(payload.get("approval_id") or f"apr_{ULID()}")
        summary = str(payload.get("summary") or "组织待拍板事项").strip()[:200]
        seat_name_raw = payload.get("seat_name")
        seat_name = str(seat_name_raw) if isinstance(seat_name_raw, str) and seat_name_raw else None
        due_at = _parse_optional_dt(payload.get("due_at"))
        comp_scope = await self._system_scope(
            scope.owner_id, compartment_realm_id=rec.compartment.realm_id
        )
        if comp_scope is None:
            return
        card = OrgItemCard(
            item_kind="approval",
            ref_id=approval_id,
            org_name=rec.display_name,
            seat_name=seat_name,
            summary=summary,
            due_at=due_at,
            state="pending",
        )
        msg = Message(
            id=f"msg_{ULID()}",
            role="butler",
            text=f"「{rec.display_name}」发来一件待拍板事项：{summary}",
            at=self._clock(),
            attachments=(),
            commission_ids=(),
            cards=(card,),
            label=Label(rec.compartment, "verified"),
            n=0,
            asks_owner=True,
            proactive=True,
        )
        await self._docs().append_message(comp_scope, msg)
        notifier = self._notifier()
        if notifier is not None:
            await notifier.notify(
                scope,
                Notification(
                    kind="decision",
                    urgency="interrupt",
                    title=f"{rec.display_name}：待拍板",
                    body=summary,
                    ref=approval_id,
                    proactive=False,
                ),
            )

    async def send_approval_decision(
        self,
        scope: Scope,
        *,
        realm_id: str,
        approval_id: str,
        approved: bool,
        idempotency_key: str | None = None,
    ) -> str:
        """成员拍板后经互联发回 ``approval.decision``（仅含固定结构化字段，零私人上下文）。"""
        records = await self._compartments().list_compartments(scope, include_exited=False)
        rec = next((r for r in records if r.compartment.realm_id == realm_id), None)
        if rec is None or rec.binding_id is None:
            raise NotFoundError(f"活跃组织隔间 {realm_id} 不存在或未绑定互联")
        aid = approval_id.strip()
        if not aid:
            raise InvalidRequestError("审批编号不能为空")
        box = self._outbox()
        if box is None:
            raise InvalidRequestError("互联发件箱未接通")
        idem = idempotency_key or f"apr:{aid}:{'approved' if approved else 'rejected'}"
        return await box.send(
            scope,
            rec.binding_id,
            topic="approval.decision",
            payload={"approval_id": aid, "decision": "approved" if approved else "rejected"},
            idempotency_key=idem,
        )


__all__ = [
    "ENVELOPE_HANDLER",
    "INBOX_COLLECTION",
    "JOINED_HANDLER",
    "CompartmentInboxHandlers",
]
