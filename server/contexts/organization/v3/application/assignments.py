"""席位交办流转与匠人验收应用服务（O2 设计稿第 5.2 节）。

负责：
- 三种坐席派活（``member`` 经互联 ``assignment.dispatch``、``assisted`` 先派组织工坊出初稿再发复核成员、
  ``artisan`` 派组织工坊并经 ``SeatAcceptance`` 代码验收才能结案）；
- 成员回执（``accepted`` / ``declined`` / ``reschedule_requested`` / 交付）：推辞与商量改期是合法业务状态，
  更新委托与通知管理员带备选方案，绝不当系统异常重试轰炸成员；
- 匠人审批席位验收不通过时保留 ``pending_acceptance``、升级到唯一管理员「等我」；
- 处理 ``federation.MemberLeft``：将离职成员所坐席位标待补人、挂起在途交办并通知管理员。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.contexts.organization.api import Assignment, AssignmentId, SeatId
from server.contexts.organization.events import (
    AssignmentAccepted,
    AssignmentDispatched,
    AssignmentUpdated,
)
from server.contexts.organization.v3.adapters.documents import (
    APPROVAL_COLLECTION,
    ASSIGNMENT_COLLECTION,
    SEAT_COLLECTION,
    AssignmentRecord,
    OrgApprovalRecord,
    OrgDocuments,
    approval_to_body,
    assignment_to_body,
    seat_to_body,
)
from server.contexts.organization.v3.domain.acceptance import (
    AcceptanceResult,
    ArtisanDecision,
    ArtisanSubmission,
    verify_artisan_approval,
)
from server.contexts.organization.v3.domain.rules import match_rule
from server.contexts.organization.v3.domain.seats import mark_seat_vacant, seat_held_by_member
from server.contexts.steward.commission.api import Blocker, CommissionApi, CommissionStep
from server.contexts.workshop.api import JobSpec, WorkshopApi
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.notify.ports import Notification, Notifier
from server.kernel.scope import OWNER_LABEL, Actor, Label

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.organization.v3.domain.seats import SeatState
    from server.kernel.federation.ports import BindingId, FederationOutbox
    from server.kernel.scope import Scope

from server.contexts.organization.api import MemberUpdateState

__all_member_update = MemberUpdateState
"""成员经互联发回的交办状态更新。"""

_ACTIVE_FOR_MEMBER = frozenset({"dispatched", "accepted", "draft_ready", "reschedule_requested"})
"""允许成员更新或交付的交办状态。"""


def new_assignment_id() -> AssignmentId:
    """生成新的交办标识（``asg_`` 加 ULID）。"""
    return AssignmentId(f"asg_{ULID()}")


class AssignmentFlow:
    """席位交办与匠人验收的应用编排器。"""

    def __init__(
        self,
        *,
        docs: OrgDocuments,
        clock: Callable[[], datetime],
        outbox: Callable[[], FederationOutbox | None],
        workshop: Callable[[], WorkshopApi | None],
        notifier: Callable[[], Notifier | None],
        commission: Callable[[], CommissionApi | None],
    ) -> None:
        """注入组织文档仓储、时钟与可选互联/工坊/通知/委托端口。"""
        self._docs = docs
        self._clock = clock
        self._outbox = outbox
        self._workshop = workshop
        self._notifier = notifier
        self._commission = commission

    async def dispatch(
        self,
        org_scope: Scope,
        seat_state: SeatState,
        *,
        brief: str,
        commission_id: str | None,
        due_at: datetime | None,
        approval_id: str | None = None,
    ) -> Assignment:
        """派一件交办到指定席位，按坐席形态发往成员或组织工坊。"""
        if not brief.strip():
            raise InvalidRequestError("交办内容不能为空")
        if seat_state.vacant:
            raise ConflictError("该席位当前待补人，请先交接指定接替者或匠人")

        seat = seat_state.seat
        now = self._clock()
        existing = await self._docs.list_assignments(org_scope)
        next_seq = max((item.seq for item in existing), default=0) + 1
        assignment = Assignment(
            assignment_id=new_assignment_id(),
            seat_id=seat.seat_id,
            commission_id=commission_id,
            brief=brief,
            state="dispatched",
            due_at=due_at,
        )
        record = AssignmentRecord(
            assignment=assignment,
            seq=next_seq,
            holder_kind=seat.holder_kind,
            member_binding_id=seat.member_binding_id,
            artisan_id=seat.artisan_id,
            approval_id=approval_id,
            created_at=now,
            updated_at=now,
        )
        await self._save_new(org_scope, record)
        await self._dispatch_downstream(org_scope, record)
        return record.assignment

    async def _save_new(self, org_scope: Scope, record: AssignmentRecord) -> None:
        """在事务里落新建交办文档并发出 ``AssignmentDispatched`` 事件。"""
        a = record.assignment
        ev = AssignmentDispatched(assignment_id=str(a.assignment_id), seat_id=str(a.seat_id),
                                  state=a.state)
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(a.assignment_id),
                assignment_to_body(record), label=OWNER_LABEL, expected_version=None,
            )
            uow.events.append("organization.AssignmentDispatched", ev.model_dump(mode="json"),
                              label=OWNER_LABEL)

    async def _dispatch_downstream(self, org_scope: Scope, record: AssignmentRecord) -> None:
        """按坐席形态把交办投递到互联发件箱或组织自己的工坊。"""
        a = record.assignment
        if record.holder_kind == "member":
            outbox = self._outbox()
            if outbox is not None and record.member_binding_id is not None:
                await outbox.send(
                    org_scope,
                    record.member_binding_id,
                    topic="assignment.dispatch",
                    payload={
                        "assignment_id": str(a.assignment_id),
                        "seat_id": str(a.seat_id),
                        "brief": a.brief,
                        "due_at": None if a.due_at is None else a.due_at.isoformat(),
                        "stage": "execute",
                    },
                    idempotency_key=f"org.asg.dispatch:{a.assignment_id}",
                )
            return

        workshop = self._workshop()
        if workshop is not None and record.artisan_id is not None:
            butler_scope = org_scope.as_actor(Actor("butler", "butler"))
            job_id = await workshop.dispatch(
                butler_scope,
                JobSpec(
                    artisan_id=record.artisan_id,
                    brief=a.brief,
                    commission_id=a.commission_id,
                    labels=(OWNER_LABEL,),
                ),
            )
            found = await self._docs.get_assignment(org_scope, a.assignment_id)
            if found is not None:
                cur, ver = found
                updated = replace(cur, job_id=str(job_id), updated_at=self._clock())
                async with self._docs.storage.unit_of_work(org_scope) as uow:
                    await uow.documents.put(
                        org_scope, ASSIGNMENT_COLLECTION, str(a.assignment_id),
                        assignment_to_body(updated), label=OWNER_LABEL, expected_version=ver,
                    )

    async def record_member_update(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        state: MemberUpdateState,
        proposed_due_at: datetime | None = None,
        note: str = "",
    ) -> Assignment:
        """处理成员发回的交办状态更新（接单 / 推辞 / 商量改期）。"""
        rec, ver = await self._must_get(org_scope, assignment_id)
        if rec.assignment.state not in _ACTIVE_FOR_MEMBER:
            raise ConflictError(f"交办 {assignment_id} 当前状态 {rec.assignment.state} 不接受成员更新")

        updated_asg = replace(rec.assignment, state=state)
        updated_rec = replace(
            rec,
            assignment=updated_asg,
            proposed_due_at=proposed_due_at,
            note=note[:500],
            updated_at=self._clock(),
        )
        ev = AssignmentUpdated(assignment_id=str(assignment_id), seat_id=str(updated_asg.seat_id),
                               state=state)
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(assignment_id),
                assignment_to_body(updated_rec), label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append("organization.AssignmentUpdated", ev.model_dump(mode="json"),
                              label=OWNER_LABEL)

        if state in ("declined", "reschedule_requested"):
            await self._report_member_pushback(org_scope, updated_rec, state=state)
        return updated_asg

    async def _report_member_pushback(
        self,
        org_scope: Scope,
        rec: AssignmentRecord,
        *,
        state: Literal["declined", "reschedule_requested"],
    ) -> None:
        """成员推辞或商量改期时：更新委托卡点并带备选方案通知管理员，绝不重试轰炸成员。"""
        a = rec.assignment
        when = "" if rec.proposed_due_at is None else f"建议改到 {rec.proposed_due_at.isoformat()}"
        if state == "reschedule_requested":
            summary = f"席位成员商量改期：{when or rec.note or '请求调整期限'}"
            alts = ("同意成员建议的新期限", "改派或交接该席位给其他成员/匠人")
        else:
            summary = f"席位成员推辞了交办：{rec.note or '暂无法承接'}"
            alts = ("交接该席位给其他成员或匠人", "由管理员亲自处理或延后安排")

        commission = self._commission()
        if commission is not None and a.commission_id is not None:
            butler_scope = org_scope.as_actor(Actor("butler", "butler"))
            existing = await commission.get(butler_scope, a.commission_id)
            if existing is not None and existing.state in ("opened", "dispatched"):
                await commission.block(
                    butler_scope,
                    a.commission_id,
                    Blocker(reason=summary[:200], alternatives=alts,
                            needs_from_owner="请决定是否接受改期或给席位换人"),
                )
            elif existing is not None and existing.state != "closed":
                await commission.advance(
                    butler_scope,
                    a.commission_id,
                    CommissionStep(kind="progress", summary=summary[:200], ref=str(a.assignment_id)),
                )

        notifier = self._notifier()
        if notifier is not None:
            await notifier.notify(
                org_scope,
                Notification(
                    kind="decision",
                    urgency="interrupt",
                    title="席位交办需要管理员拍板",
                    body=f"{summary}。备选：1）{alts[0]}；2）{alts[1]}。",
                    ref=str(a.assignment_id),
                    proactive=False,
                ),
            )

    async def record_member_delivery(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        outcome_summary: str,
        artifact_ids: tuple[str, ...] = (),
    ) -> Assignment:
        """成员交付（含 ``assisted`` 成员复核定稿）并结案。"""
        rec, ver = await self._must_get(org_scope, assignment_id)
        if rec.assignment.state not in _ACTIVE_FOR_MEMBER:
            raise ConflictError(f"交办 {assignment_id} 当前状态 {rec.assignment.state} 不能交付")
        if not outcome_summary.strip():
            raise InvalidRequestError("交付摘要不能为空")

        done_asg = replace(
            rec.assignment,
            state="completed",
            artifact_ids=tuple(dict.fromkeys((*rec.assignment.artifact_ids, *artifact_ids))),
            outcome_summary=outcome_summary.strip(),
        )
        done_rec = replace(rec, assignment=done_asg, updated_at=self._clock())
        ev = AssignmentAccepted(assignment_id=str(assignment_id), seat_id=str(done_asg.seat_id),
                                state="completed")
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(assignment_id),
                assignment_to_body(done_rec), label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append("organization.AssignmentAccepted", ev.model_dump(mode="json"),
                              label=OWNER_LABEL)
        return done_asg

    async def submit_artisan_draft(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        summary: str,
        rationale: str,
        artifact_ids: tuple[str, ...] = (),
        labels: tuple[Label, ...] = (OWNER_LABEL,),
    ) -> tuple[Assignment, AcceptanceResult]:
        """``assisted`` 席位匠人交初稿：过初验后置 ``draft_ready`` 并经互联发给复核成员。"""
        rec, ver = await self._must_get(org_scope, assignment_id)
        seat_found = await self._docs.get_seat(org_scope, rec.assignment.seat_id)
        if seat_found is None:
            raise NotFoundError(f"席位 {rec.assignment.seat_id} 不存在")
        seat_state, _ = seat_found
        if seat_state.seat.holder_kind != "assisted":
            raise ConflictError("只有匠人起草+成员复核（assisted）席位支持提交初稿")

        result = verify_artisan_approval(
            ArtisanSubmission(
                assignment_id=assignment_id,
                seat=seat_state.seat,
                action_category="",
                decision="deliverable",
                summary=summary,
                rationale=rationale,
                artifact_ids=artifact_ids,
                labels=labels,
            ),
        )
        if not result.accepted:
            escalated = await self._escalate(org_scope, rec, ver, summary=summary,
                                             artifact_ids=artifact_ids, result=result)
            return escalated, result

        ready_asg = replace(
            rec.assignment,
            state="draft_ready",
            artifact_ids=tuple(dict.fromkeys((*rec.assignment.artifact_ids, *artifact_ids))),
            outcome_summary=summary.strip(),
        )
        ready_rec = replace(rec, assignment=ready_asg, updated_at=self._clock())
        ev = AssignmentUpdated(assignment_id=str(assignment_id), seat_id=str(ready_asg.seat_id),
                               state="draft_ready")
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(assignment_id),
                assignment_to_body(ready_rec), label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append("organization.AssignmentUpdated", ev.model_dump(mode="json"),
                              label=OWNER_LABEL)

        outbox = self._outbox()
        if outbox is not None and seat_state.seat.member_binding_id is not None:
            await outbox.send(
                org_scope,
                seat_state.seat.member_binding_id,
                topic="assignment.dispatch",
                payload={
                    "assignment_id": str(assignment_id),
                    "seat_id": str(ready_asg.seat_id),
                    "brief": ready_asg.brief,
                    "stage": "review",
                    "draft_summary": ready_asg.outcome_summary,
                    "artifact_ids": list(ready_asg.artifact_ids),
                },
                idempotency_key=f"org.asg.draft:{assignment_id}",
            )
        return ready_asg, result

    async def submit_artisan_outcome(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        action_category: str,
        decision: ArtisanDecision,
        summary: str,
        rationale: str,
        artifact_ids: tuple[str, ...] = (),
        amount: float | None = None,
        labels: tuple[Label, ...] = (OWNER_LABEL,),
    ) -> tuple[Assignment, AcceptanceResult]:
        """匠人坐席（含审批席位）提交结果：先入 ``pending_acceptance``，过 ``SeatAcceptance`` 才可结案。"""
        rec, ver = await self._must_get(org_scope, assignment_id)
        seat_found = await self._docs.get_seat(org_scope, rec.assignment.seat_id)
        if seat_found is None:
            raise NotFoundError(f"席位 {rec.assignment.seat_id} 不存在")
        seat_state, _ = seat_found

        # 先落 pending_acceptance（匠人结论未经代码验收绝不直接 completed）
        pending_rec, ver = await self._mark_pending_acceptance(org_scope, rec, ver)
        rules = await self._docs.list_rules(org_scope)
        matched_rule = match_rule(rules, action_category) if action_category else None
        rule_max = None if matched_rule is None else matched_rule.max_amount
        result = verify_artisan_approval(
            ArtisanSubmission(
                assignment_id=assignment_id, seat=seat_state.seat,
                action_category=action_category, decision=decision, summary=summary,
                rationale=rationale, artifact_ids=artifact_ids, amount=amount, labels=labels,
            ),
            rule_max_amount=rule_max,
        )
        if not result.accepted:
            escalated = await self._escalate(
                org_scope, pending_rec, ver, summary=summary, artifact_ids=artifact_ids,
                result=result, action_category=action_category,
            )
            return escalated, result

        done_asg = await self._complete_accepted(
            org_scope, pending_rec, ver, summary=summary, artifact_ids=artifact_ids,
            decision=decision, seat_id=seat_state.seat.seat_id, rationale=rationale,
        )
        return done_asg, result

    async def _mark_pending_acceptance(
        self, org_scope: Scope, rec: AssignmentRecord, ver: int,
    ) -> tuple[AssignmentRecord, int]:
        """先把交办状态推进到 ``pending_acceptance`` 再交代码验收。"""
        asg = replace(rec.assignment, state="pending_acceptance")
        pending_rec = replace(rec, assignment=asg, updated_at=self._clock())
        ev = AssignmentUpdated(assignment_id=str(asg.assignment_id),
                               seat_id=str(asg.seat_id), state="pending_acceptance")
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            doc = await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(asg.assignment_id),
                assignment_to_body(pending_rec), label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append("organization.AssignmentUpdated", ev.model_dump(mode="json"),
                              label=OWNER_LABEL)
        return pending_rec, doc.version

    async def _complete_accepted(
        self, org_scope: Scope, pending_rec: AssignmentRecord, ver: int, *,
        summary: str, artifact_ids: tuple[str, ...], decision: ArtisanDecision,
        seat_id: SeatId, rationale: str,
    ) -> Assignment:
        """代码验收通过后正式结案并同步完结关联审批。"""
        pending_asg = pending_rec.assignment
        done_asg = replace(
            pending_asg, state="completed",
            artifact_ids=tuple(dict.fromkeys((*pending_asg.artifact_ids, *artifact_ids))),
            outcome_summary=summary.strip(),
        )
        done_rec = replace(pending_rec, assignment=done_asg, escalated_to_admin=False,
                           escalation_reasons=(), updated_at=self._clock())
        ev = AssignmentAccepted(assignment_id=str(done_asg.assignment_id),
                                seat_id=str(done_asg.seat_id), state="completed")
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(done_asg.assignment_id),
                assignment_to_body(done_rec), label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append("organization.AssignmentAccepted", ev.model_dump(mode="json"),
                              label=OWNER_LABEL)
        await self._resolve_linked_approval(
            org_scope, done_rec, decision=decision, seat_id=seat_id, reason=rationale,
        )
        return done_asg

    async def _resolve_linked_approval(
        self,
        org_scope: Scope,
        rec: AssignmentRecord,
        *,
        decision: ArtisanDecision,
        seat_id: SeatId,
        reason: str,
    ) -> None:
        """匠人审批席位验收通过后，同步完结关联的组织审批记录（``basis="seat_accepted"``）。"""
        if rec.approval_id is None or decision not in ("approved", "rejected"):
            return
        found = await self._docs.get_approval(org_scope, rec.approval_id)
        if found is None:
            return
        apr, apr_ver = found
        resolved = replace(
            apr,
            state=decision,
            decision_by=f"seat:{seat_id}",
            basis="seat_accepted",
            reason=reason[:500],
            resolved_at=self._clock(),
        )
        await self._docs.put_approval(org_scope, resolved, expected_version=apr_ver)

    async def _escalate(
        self,
        org_scope: Scope,
        rec: AssignmentRecord,
        ver: int,
        *,
        summary: str,
        artifact_ids: tuple[str, ...],
        result: AcceptanceResult,
        action_category: str = "",
    ) -> Assignment:
        """验收不通过：保持 ``pending_acceptance``、写待管理员拍板记录并通知唯一管理员「等我」。"""
        now = self._clock()
        asg = replace(
            rec.assignment,
            state="pending_acceptance",
            artifact_ids=tuple(dict.fromkeys((*rec.assignment.artifact_ids, *artifact_ids))),
            outcome_summary=summary.strip() or rec.assignment.outcome_summary,
        )
        approval_id = rec.approval_id or f"apr_{ULID()}"
        updated = replace(
            rec,
            assignment=asg,
            escalated_to_admin=True,
            escalation_reasons=result.reasons,
            approval_id=approval_id,
            updated_at=now,
        )
        existing_apr = await self._docs.get_approval(org_scope, approval_id)
        apr_ver = None if existing_apr is None else existing_apr[1]
        apr = OrgApprovalRecord(
            approval_id=approval_id,
            action_category=action_category or "seat.acceptance",
            summary=(summary.strip() or asg.brief)[:200],
            seat_id=asg.seat_id,
            assignment_id=asg.assignment_id,
            state="pending_admin",
            reason="；".join(result.reasons)[:500],
            tainted=any("external" in r for r in result.reasons),
            created_at=now if existing_apr is None else existing_apr[0].created_at,
        )
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(asg.assignment_id),
                assignment_to_body(updated), label=OWNER_LABEL, expected_version=ver,
            )
            await uow.documents.put(
                org_scope, APPROVAL_COLLECTION, approval_id,
                approval_to_body(apr), label=OWNER_LABEL, expected_version=apr_ver,
            )

        notifier = self._notifier()
        if notifier is not None:
            await notifier.notify(
                org_scope,
                Notification(
                    kind="decision",
                    urgency="interrupt",
                    title="匠人坐席结果未通过验收，等待管理员拍板",
                    body="；".join(result.reasons)[:400],
                    ref=str(asg.assignment_id),
                    proactive=False,
                ),
            )
        return asg

    async def resolve_escalated(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        approved: bool,
        summary: str = "",
    ) -> Assignment:
        """管理员亲自拍板已升级的 ``pending_acceptance`` 交办。"""
        rec, ver = await self._must_get(org_scope, assignment_id)
        if rec.assignment.state != "pending_acceptance":
            raise ConflictError(f"交办 {assignment_id} 不在待验收状态")
        next_state: Literal["completed", "cancelled"] = "completed" if approved else "cancelled"
        done_asg = replace(
            rec.assignment,
            state=next_state,
            outcome_summary=summary.strip() or rec.assignment.outcome_summary,
        )
        done_rec = replace(rec, assignment=done_asg, escalated_to_admin=False,
                           updated_at=self._clock())
        ev_name = "organization.AssignmentAccepted" if approved else "organization.AssignmentUpdated"
        ev: Any = (
            AssignmentAccepted(assignment_id=str(assignment_id), seat_id=str(done_asg.seat_id),
                               state="completed")
            if approved
            else AssignmentUpdated(assignment_id=str(assignment_id), seat_id=str(done_asg.seat_id),
                                   state="cancelled")
        )
        async with self._docs.storage.unit_of_work(org_scope) as uow:
            await uow.documents.put(
                org_scope, ASSIGNMENT_COLLECTION, str(assignment_id),
                assignment_to_body(done_rec), label=OWNER_LABEL, expected_version=ver,
            )
            uow.events.append(ev_name, ev.model_dump(mode="json"), label=OWNER_LABEL)

        if rec.approval_id is not None:
            found_apr = await self._docs.get_approval(org_scope, rec.approval_id)
            if found_apr is not None:
                apr, apr_ver = found_apr
                resolved = replace(
                    apr,
                    state="approved" if approved else "rejected",
                    decision_by=org_scope.actor.id,
                    basis="owner_said",
                    reason=summary[:500],
                    resolved_at=self._clock(),
                )
                await self._docs.put_approval(org_scope, resolved, expected_version=apr_ver)
        return done_asg

    async def handle_member_left(self, org_scope: Scope, binding_id: BindingId) -> list[SeatId]:
        """订阅 ``federation.MemberLeft``：将离职成员席位标待补人、挂起在途交办并通知管理员。"""
        all_seats = await self._docs.list_seats(org_scope)
        affected: list[SeatId] = []
        now = self._clock()
        for state in all_seats:
            if not seat_held_by_member(state, binding_id):
                continue
            found = await self._docs.get_seat(org_scope, state.seat.seat_id)
            if found is None:
                continue
            cur_state, seat_ver = found
            vacant_state = mark_seat_vacant(cur_state.seat, reason="member_left")
            async with self._docs.storage.unit_of_work(org_scope) as uow:
                await uow.documents.put(
                    org_scope, SEAT_COLLECTION, str(state.seat.seat_id),
                    seat_to_body(vacant_state), label=OWNER_LABEL, expected_version=seat_ver,
                )
            affected.append(state.seat.seat_id)
            await self._suspend_in_flight(org_scope, state.seat.seat_id, now=now)

        notifier = self._notifier()
        if affected and notifier is not None:
            names = "、".join(str(sid) for sid in affected)
            await notifier.notify(
                org_scope,
                Notification(
                    kind="concern",
                    urgency="interrupt",
                    title="成员已退出组织，有席位待补人",
                    body=f"受影响席位：{names}。在途交办已挂起，请指定接替成员或匠人。",
                    ref=str(binding_id),
                    proactive=True,
                ),
            )
        return affected

    async def _suspend_in_flight(self, org_scope: Scope, seat_id: SeatId, *,
                                 now: datetime) -> None:
        """把离职成员席位上的在途交办标记为挂起。"""
        items = await self._docs.list_assignments(org_scope, seat_id=seat_id)
        for rec in items:
            if rec.assignment.state not in _ACTIVE_FOR_MEMBER:
                continue
            found = await self._docs.get_assignment(org_scope, rec.assignment.assignment_id)
            if found is None:
                continue
            cur, ver = found
            updated = replace(
                cur,
                suspended=True,
                note="原坐席成员已退出组织，在途交办已挂起，等待管理员交接",
                updated_at=now,
            )
            async with self._docs.storage.unit_of_work(org_scope) as uow:
                await uow.documents.put(
                    org_scope, ASSIGNMENT_COLLECTION, str(cur.assignment.assignment_id),
                    assignment_to_body(updated), label=OWNER_LABEL, expected_version=ver,
                )

    async def _must_get(self, org_scope: Scope,
                        assignment_id: AssignmentId) -> tuple[AssignmentRecord, int]:
        """取交办记录；不存在抛 ``NotFoundError``。"""
        found = await self._docs.get_assignment(org_scope, assignment_id)
        if found is None:
            raise NotFoundError(f"交办 {assignment_id} 不存在")
        return found


__all__ = ["AssignmentFlow", "MemberUpdateState", "new_assignment_id"]
