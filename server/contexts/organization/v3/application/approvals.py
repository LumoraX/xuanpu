"""组织审批路由（O2 设计稿第 5.1、5.2 节）：按制度派审批席位，无指定或染外来退回唯一管理员。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from ulid import ULID

from server.contexts.organization.v3.adapters.documents import OrgApprovalRecord, OrgDocuments
from server.contexts.organization.v3.domain.rules import resolve_approver
from server.kernel.errors import ConflictError, NotFoundError, PermissionDeniedError
from server.kernel.notify.ports import Notification, Notifier
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.organization.v3.application.assignments import AssignmentFlow
    from server.kernel.federation.ports import BindingId, FederationOutbox
    from server.kernel.scope import Scope


class ApprovalRouter:
    """将组织审批按 ``OrgRule`` 路由到负责席位或唯一管理员。"""

    def __init__(
        self,
        *,
        docs: OrgDocuments,
        assignments: AssignmentFlow,
        outbox: Callable[[], FederationOutbox | None],
        notifier: Callable[[], Notifier | None],
        clock: Callable[[], datetime],
    ) -> None:
        """注入仓储、交办流转器、互联发件箱、通知与时钟。"""
        self._docs = docs
        self._assignments = assignments
        self._outbox = outbox
        self._notifier = notifier
        self._clock = clock

    async def route(
        self,
        org_scope: Scope,
        *,
        action_category: str,
        summary: str,
        tainted: bool = False,
        source_connection: str | None = None,
        source_event_id: str | None = None,
    ) -> OrgApprovalRecord:
        """路由一件组织审批。

        规则：
        - 输入染外部不可信内容（``tainted=True``）时，一律停在唯一管理员「等我」（ADR 0032 第 14 条）；
        - 按 ``OrgRule`` 找到活跃审批席位：成员席位经互联发 ``approval.request``，匠人/协助席位派交办
          待 ``SeatAcceptance``；
        - 无制度指定或席位待补人时，直接落 ``pending_admin`` 通知唯一管理员。
        """
        now = self._clock()
        approval_id = f"apr_{ULID()}"
        rules = await self._docs.list_rules(org_scope)
        seats = {s.seat.seat_id: s for s in await self._docs.list_seats(org_scope)}
        seat_state, _rule = resolve_approver(rules, seats, action_category)
        label = EXTERNAL_LABEL if tainted else OWNER_LABEL

        if tainted or seat_state is None:
            return await self._route_to_admin(
                org_scope, approval_id=approval_id, action_category=action_category,
                summary=summary, tainted=tainted, source_connection=source_connection,
                source_event_id=source_event_id, now=now, label=label,
            )
        if seat_state.seat.holder_kind == "member":
            return await self._route_to_member_seat(
                org_scope, approval_id=approval_id, action_category=action_category,
                summary=summary, seat_state=seat_state, source_connection=source_connection,
                source_event_id=source_event_id, now=now,
            )
        return await self._route_to_artisan_seat(
            org_scope, approval_id=approval_id, action_category=action_category,
            summary=summary, seat_state=seat_state, source_connection=source_connection,
            source_event_id=source_event_id, now=now,
        )

    async def _route_to_admin(
        self, org_scope: Scope, *, approval_id: str, action_category: str, summary: str,
        tainted: bool, source_connection: str | None, source_event_id: str | None,
        now: datetime, label: Any,
    ) -> OrgApprovalRecord:
        """回落或染外来升级到唯一管理员「等我」。"""
        record = OrgApprovalRecord(
            approval_id=approval_id, action_category=action_category, summary=summary[:200],
            seat_id=None, assignment_id=None, state="pending_admin",
            reason="由外部事件触发，须由管理员拍板" if tainted else "未指定审批席位，交由管理员拍板",
            tainted=tainted, source_connection=source_connection,
            source_event_id=source_event_id, created_at=now,
        )
        await self._docs.put_approval(org_scope, record, expected_version=None, label=label)
        await self._notify_admin(org_scope, record)
        return record

    async def _route_to_member_seat(
        self, org_scope: Scope, *, approval_id: str, action_category: str, summary: str,
        seat_state: Any, source_connection: str | None, source_event_id: str | None,
        now: datetime,
    ) -> OrgApprovalRecord:
        """发往成员审批席位（经互联 ``approval.request``）。"""
        seat = seat_state.seat
        record = OrgApprovalRecord(
            approval_id=approval_id, action_category=action_category, summary=summary[:200],
            seat_id=seat.seat_id, assignment_id=None, state="pending_seat", tainted=False,
            source_connection=source_connection, source_event_id=source_event_id, created_at=now,
        )
        await self._docs.put_approval(org_scope, record, expected_version=None)
        outbox = self._outbox()
        if outbox is not None and seat.member_binding_id is not None:
            await outbox.send(
                org_scope, seat.member_binding_id, topic="approval.request",
                payload={"approval_id": approval_id, "action_category": action_category,
                         "seat_id": str(seat.seat_id), "summary": record.summary},
                idempotency_key=f"org.apr.req:{approval_id}",
            )
        return record

    async def _route_to_artisan_seat(
        self, org_scope: Scope, *, approval_id: str, action_category: str, summary: str,
        seat_state: Any, source_connection: str | None, source_event_id: str | None,
        now: datetime,
    ) -> OrgApprovalRecord:
        """派往匠人或协助审批席位（须经 ``SeatAcceptance`` 代码验收才能结案）。"""
        asg = await self._assignments.dispatch(
            org_scope, seat_state, brief=f"审批事项（{action_category}）：{summary}",
            commission_id=None, due_at=None, approval_id=approval_id,
        )
        record = OrgApprovalRecord(
            approval_id=approval_id, action_category=action_category, summary=summary[:200],
            seat_id=seat_state.seat.seat_id, assignment_id=asg.assignment_id,
            state="pending_seat", tainted=False, source_connection=source_connection,
            source_event_id=source_event_id, created_at=now,
        )
        await self._docs.put_approval(org_scope, record, expected_version=None)
        return record

    async def resolve_by_admin(
        self,
        org_scope: Scope,
        approval_id: str,
        *,
        approved: bool,
        reason: str = "",
    ) -> OrgApprovalRecord:
        """组织唯一管理员亲手拍板一条组织审批。"""
        found = await self._docs.get_approval(org_scope, approval_id)
        if found is None:
            raise NotFoundError(f"组织审批 {approval_id} 不存在")
        rec, ver = found
        if rec.state in ("approved", "rejected"):
            raise ConflictError(f"组织审批 {approval_id} 已结案")
        done = replace(
            rec,
            state="approved" if approved else "rejected",
            decision_by=org_scope.actor.id,
            basis="owner_said",
            reason=reason[:500],
            resolved_at=self._clock(),
        )
        return await self._docs.put_approval(org_scope, done, expected_version=ver)

    async def record_member_decision(
        self,
        org_scope: Scope,
        approval_id: str,
        *,
        sender_binding_id: BindingId,
        approved: bool,
        reason: str = "",
    ) -> OrgApprovalRecord:
        """处理负责审批席位的成员经互联发回的 ``approval.decision`` 拍板回执。"""
        found = await self._docs.get_approval(org_scope, approval_id)
        if found is None:
            raise NotFoundError(f"组织审批 {approval_id} 不存在")
        rec, ver = found
        if rec.state != "pending_seat" or rec.seat_id is None:
            raise ConflictError(f"组织审批 {approval_id} 当前不由成员席位拍板")
        seat_found = await self._docs.get_seat(org_scope, rec.seat_id)
        if seat_found is None or seat_found[0].seat.member_binding_id != sender_binding_id:
            raise PermissionDeniedError("发信成员不是该审批席位的现任成员")
        done = replace(
            rec,
            state="approved" if approved else "rejected",
            decision_by=str(sender_binding_id),
            basis="seat_accepted",
            reason=reason[:500],
            resolved_at=self._clock(),
        )
        return await self._docs.put_approval(org_scope, done, expected_version=ver)

    async def _notify_admin(self, org_scope: Scope, rec: OrgApprovalRecord) -> None:
        """通知唯一管理员「等我」拍板。"""
        notifier = self._notifier()
        if notifier is None:
            return
        await notifier.notify(
            org_scope,
            Notification(
                kind="decision",
                urgency="interrupt",
                title="组织审批等待管理员拍板",
                body=f"{rec.summary}（{rec.reason}）",
                ref=rec.approval_id,
                proactive=False,
            ),
        )


__all__ = ["ApprovalRouter"]
