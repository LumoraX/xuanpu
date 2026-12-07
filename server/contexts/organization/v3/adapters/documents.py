"""组织上下文第三版的七个文档集合读写（W4-0 契约稿第 10.3 节）。

独占集合：
- ``organization.profile``：组织档案（含 ``admin_owner_id``、``admin_binding_id``）；
- ``organization.seat``：席位与待补人标记；
- ``organization.goal``：组织目标（同时生效 ≤ 5 条）；
- ``organization.rule``：组织制度；
- ``organization.subscription``：外部系统事件订阅；
- ``organization.assignment``：派到席位的交办；
- ``organization.approval``：组织审批路由记录。

所有读写都带调用方 ``Scope``，严格按 ``owner_id`` 隔离，不新增任何 SQL 迁移。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.organization.api import Assignment, AssignmentId, Goal, GoalId, Seat, SeatId
from server.contexts.organization.v3.domain.rules import EventSubscription, OrgRule
from server.contexts.organization.v3.domain.seats import SeatState
from server.kernel.federation.ports import BindingId
from server.kernel.scope import OWNER_LABEL, Label, OwnerId

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.storage.ports import Document, DocumentStore, Storage

PROFILE_COLLECTION = "organization.profile"
SEAT_COLLECTION = "organization.seat"
GOAL_COLLECTION = "organization.goal"
RULE_COLLECTION = "organization.rule"
SUBSCRIPTION_COLLECTION = "organization.subscription"
ASSIGNMENT_COLLECTION = "organization.assignment"
APPROVAL_COLLECTION = "organization.approval"
PROFILE_DOC_ID = "profile"

ApprovalState = Literal["pending_seat", "pending_admin", "approved", "rejected"]
"""组织审批记录的状态。"""


@dataclass(frozen=True)
class OrgProfileDoc:
    """组织档案文档（存在组织玄圃的 ``organization.profile``）。"""

    org_owner_id: OwnerId
    admin_owner_id: OwnerId
    admin_binding_id: BindingId
    display_name: str
    locale: str
    timezone: str
    created_at: datetime


@dataclass(frozen=True)
class AssignmentRecord:
    """交办文档记录：包含公开 ``Assignment`` 与内部流转元数据。"""

    assignment: Assignment
    seq: int
    holder_kind: Literal["member", "artisan", "assisted"]
    member_binding_id: BindingId | None
    artisan_id: str | None
    job_id: str | None = None
    proposed_due_at: datetime | None = None
    note: str = ""
    suspended: bool = False
    escalated_to_admin: bool = False
    escalation_reasons: tuple[str, ...] = ()
    approval_id: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True)
class OrgApprovalRecord:
    """组织审批路由记录（存在 ``organization.approval``）。"""

    approval_id: str
    action_category: str
    summary: str
    seat_id: SeatId | None
    assignment_id: AssignmentId | None
    state: ApprovalState
    decision_by: str | None = None
    basis: str | None = None
    reason: str = ""
    tainted: bool = False
    source_connection: str | None = None
    source_event_id: str | None = None
    created_at: datetime | None = None
    resolved_at: datetime | None = None


def _opt_dt(raw: str | None) -> datetime | None:
    """可选 ISO 时间字符串解析。"""
    return None if raw is None else datetime.fromisoformat(raw)


def _iso_opt(value: datetime | None) -> str | None:
    """可选时间转 ISO 字符串。"""
    return None if value is None else value.isoformat()


def profile_to_body(doc: OrgProfileDoc) -> dict[str, Any]:
    """组织档案 → 文档正文。"""
    return {
        "org_owner_id": str(doc.org_owner_id),
        "admin_owner_id": str(doc.admin_owner_id),
        "admin_binding_id": str(doc.admin_binding_id),
        "display_name": doc.display_name,
        "locale": doc.locale,
        "timezone": doc.timezone,
        "created_at": doc.created_at.isoformat(),
    }


def profile_from_body(body: Mapping[str, Any]) -> OrgProfileDoc:
    """文档正文 → 组织档案。"""
    return OrgProfileDoc(
        org_owner_id=OwnerId(body["org_owner_id"]),
        admin_owner_id=OwnerId(body["admin_owner_id"]),
        admin_binding_id=BindingId(body["admin_binding_id"]),
        display_name=body["display_name"],
        locale=body["locale"],
        timezone=body["timezone"],
        created_at=datetime.fromisoformat(body["created_at"]),
    )


def seat_to_body(state: SeatState) -> dict[str, Any]:
    """席位状态 → 文档正文。"""
    s = state.seat
    return {
        "seat_id": str(s.seat_id),
        "name": s.name,
        "responsibility": s.responsibility,
        "sla_hours": s.sla_hours,
        "permissions": list(s.permissions),
        "holder_kind": s.holder_kind,
        "member_binding_id": None if s.member_binding_id is None else str(s.member_binding_id),
        "artisan_id": s.artisan_id,
        "is_approver": s.is_approver,
        "vacant": state.vacant,
        "vacant_reason": state.vacant_reason,
    }


def seat_from_body(body: Mapping[str, Any]) -> SeatState:
    """文档正文 → 席位状态。"""
    binding = body["member_binding_id"]
    seat = Seat(
        seat_id=SeatId(body["seat_id"]),
        name=body["name"],
        responsibility=body["responsibility"],
        sla_hours=int(body["sla_hours"]),
        permissions=tuple(body["permissions"]),
        holder_kind=body["holder_kind"],
        member_binding_id=None if binding is None else BindingId(binding),
        artisan_id=body["artisan_id"],
        is_approver=bool(body["is_approver"]),
    )
    return SeatState(seat=seat, vacant=bool(body["vacant"]), vacant_reason=body["vacant_reason"])


def goal_to_body(goal: Goal) -> dict[str, Any]:
    """组织目标 → 文档正文（不含任何成员打分或排名字段）。"""
    return {
        "goal_id": str(goal.goal_id),
        "title": goal.title,
        "why": goal.why,
        "deadline": goal.deadline.isoformat(),
        "responsible_seat_id": str(goal.responsible_seat_id),
        "criteria": goal.criteria,
        "priority": goal.priority,
        "state": goal.state,
    }


def goal_from_body(body: Mapping[str, Any]) -> Goal:
    """文档正文 → 组织目标。"""
    return Goal(
        goal_id=GoalId(body["goal_id"]),
        title=body["title"],
        why=body["why"],
        deadline=date.fromisoformat(body["deadline"]),
        responsible_seat_id=SeatId(body["responsible_seat_id"]),
        criteria=body["criteria"],
        priority=int(body["priority"]),
        state=body["state"],
    )


def rule_to_body(rule: OrgRule) -> dict[str, Any]:
    """组织制度 → 文档正文。"""
    return {
        "rule_id": rule.rule_id,
        "action_category": rule.action_category,
        "approver_seat_id": None if rule.approver_seat_id is None else str(rule.approver_seat_id),
        "allow_member_artisans": rule.allow_member_artisans,
        "max_amount": rule.max_amount,
        "description": rule.description,
    }


def rule_from_body(body: Mapping[str, Any]) -> OrgRule:
    """文档正文 → 组织制度。"""
    seat_id = body["approver_seat_id"]
    return OrgRule(
        rule_id=body["rule_id"],
        action_category=body["action_category"],
        approver_seat_id=None if seat_id is None else SeatId(seat_id),
        allow_member_artisans=bool(body["allow_member_artisans"]),
        max_amount=body["max_amount"],
        description=body["description"],
    )


def subscription_to_body(sub: EventSubscription) -> dict[str, Any]:
    """外部事件订阅 → 文档正文。"""
    return {
        "subscription_id": sub.subscription_id,
        "source": sub.source,
        "event_type": sub.event_type,
        "target_seat_id": str(sub.target_seat_id),
        "enabled": sub.enabled,
        "enabled_by_admin_id": sub.enabled_by_admin_id,
        "description": sub.description,
    }


def subscription_from_body(body: Mapping[str, Any]) -> EventSubscription:
    """文档正文 → 外部事件订阅。"""
    return EventSubscription(
        subscription_id=body["subscription_id"],
        source=body["source"],
        event_type=body["event_type"],
        target_seat_id=SeatId(body["target_seat_id"]),
        enabled=bool(body["enabled"]),
        enabled_by_admin_id=body["enabled_by_admin_id"],
        description=body["description"],
    )


def assignment_to_body(rec: AssignmentRecord) -> dict[str, Any]:
    """交办记录 → 文档正文。"""
    a = rec.assignment
    return {
        "assignment_id": str(a.assignment_id),
        "seat_id": str(a.seat_id),
        "commission_id": a.commission_id,
        "brief": a.brief,
        "state": a.state,
        "due_at": _iso_opt(a.due_at),
        "artifact_ids": list(a.artifact_ids),
        "outcome_summary": a.outcome_summary,
        "seq": rec.seq,
        "holder_kind": rec.holder_kind,
        "member_binding_id": (
            None if rec.member_binding_id is None else str(rec.member_binding_id)
        ),
        "artisan_id": rec.artisan_id,
        "job_id": rec.job_id,
        "proposed_due_at": _iso_opt(rec.proposed_due_at),
        "note": rec.note,
        "suspended": rec.suspended,
        "escalated_to_admin": rec.escalated_to_admin,
        "escalation_reasons": list(rec.escalation_reasons),
        "approval_id": rec.approval_id,
        "created_at": _iso_opt(rec.created_at),
        "updated_at": _iso_opt(rec.updated_at),
    }


def assignment_from_body(body: Mapping[str, Any]) -> AssignmentRecord:
    """文档正文 → 交办记录。"""
    binding = body["member_binding_id"]
    assignment = Assignment(
        assignment_id=AssignmentId(body["assignment_id"]),
        seat_id=SeatId(body["seat_id"]),
        commission_id=body["commission_id"],
        brief=body["brief"],
        state=body["state"],
        due_at=_opt_dt(body["due_at"]),
        artifact_ids=tuple(body["artifact_ids"]),
        outcome_summary=body["outcome_summary"],
    )
    return AssignmentRecord(
        assignment=assignment,
        seq=int(body["seq"]),
        holder_kind=body["holder_kind"],
        member_binding_id=None if binding is None else BindingId(binding),
        artisan_id=body["artisan_id"],
        job_id=body["job_id"],
        proposed_due_at=_opt_dt(body["proposed_due_at"]),
        note=body["note"],
        suspended=bool(body["suspended"]),
        escalated_to_admin=bool(body["escalated_to_admin"]),
        escalation_reasons=tuple(body["escalation_reasons"]),
        approval_id=body["approval_id"],
        created_at=_opt_dt(body["created_at"]),
        updated_at=_opt_dt(body["updated_at"]),
    )


def approval_to_body(rec: OrgApprovalRecord) -> dict[str, Any]:
    """组织审批记录 → 文档正文。"""
    return {
        "approval_id": rec.approval_id,
        "action_category": rec.action_category,
        "summary": rec.summary,
        "seat_id": None if rec.seat_id is None else str(rec.seat_id),
        "assignment_id": None if rec.assignment_id is None else str(rec.assignment_id),
        "state": rec.state,
        "decision_by": rec.decision_by,
        "basis": rec.basis,
        "reason": rec.reason,
        "tainted": rec.tainted,
        "source_connection": rec.source_connection,
        "source_event_id": rec.source_event_id,
        "created_at": _iso_opt(rec.created_at),
        "resolved_at": _iso_opt(rec.resolved_at),
    }


def approval_from_body(body: Mapping[str, Any]) -> OrgApprovalRecord:
    """文档正文 → 组织审批记录。"""
    seat_id = body["seat_id"]
    asg_id = body["assignment_id"]
    return OrgApprovalRecord(
        approval_id=body["approval_id"],
        action_category=body["action_category"],
        summary=body["summary"],
        seat_id=None if seat_id is None else SeatId(seat_id),
        assignment_id=None if asg_id is None else AssignmentId(asg_id),
        state=body["state"],
        decision_by=body["decision_by"],
        basis=body["basis"],
        reason=body["reason"],
        tainted=bool(body["tainted"]),
        source_connection=body["source_connection"],
        source_event_id=body["source_event_id"],
        created_at=_opt_dt(body["created_at"]),
        resolved_at=_opt_dt(body["resolved_at"]),
    )


async def query_all(docs: DocumentStore, scope: Any, collection: str, *,
                    where: Mapping[str, Any] | None = None,
                    order_by: str | None = None) -> list[Document]:
    """翻页读完某集合符合条件的全部文档。"""
    items: list[Document] = []
    after: str | None = None
    while True:
        page = await docs.query(scope, collection, where=where, order_by=order_by,
                                limit=100, after=after)
        items.extend(page.items)
        if page.next_after is None:
            return items
        after = page.next_after


class OrgDocuments:
    """组织上下文七个集合的仓储封装。"""

    def __init__(self, storage: Callable[[], Storage]) -> None:
        """注入通用存储的延迟取法。"""
        self._storage = storage

    @property
    def storage(self) -> Storage:
        """当前存储实例。"""
        return self._storage()

    async def get_profile(self, scope: Any) -> OrgProfileDoc | None:
        """读组织档案文档；没有返回 ``None``。"""
        doc = await self.storage.documents.get(scope, PROFILE_COLLECTION, PROFILE_DOC_ID)
        return None if doc is None else profile_from_body(doc.body)

    async def list_seats(self, scope: Any) -> list[SeatState]:
        """列全部席位状态。"""
        docs = await query_all(self.storage.documents, scope, SEAT_COLLECTION)
        return [seat_from_body(d.body) for d in docs]

    async def get_seat(self, scope: Any, seat_id: SeatId) -> tuple[SeatState, int] | None:
        """读单个席位状态与版本号。"""
        doc = await self.storage.documents.get(scope, SEAT_COLLECTION, str(seat_id))
        return None if doc is None else (seat_from_body(doc.body), doc.version)

    async def list_goals(self, scope: Any) -> list[Goal]:
        """列全部组织目标（含生效与停用）。"""
        docs = await query_all(self.storage.documents, scope, GOAL_COLLECTION)
        return [goal_from_body(d.body) for d in docs]

    async def get_goal(self, scope: Any, goal_id: GoalId) -> tuple[Goal, int] | None:
        """读单条目标与版本号。"""
        doc = await self.storage.documents.get(scope, GOAL_COLLECTION, str(goal_id))
        return None if doc is None else (goal_from_body(doc.body), doc.version)

    async def list_rules(self, scope: Any) -> list[OrgRule]:
        """列全部组织制度。"""
        docs = await query_all(self.storage.documents, scope, RULE_COLLECTION)
        return [rule_from_body(d.body) for d in docs]

    async def list_subscriptions(self, scope: Any) -> list[EventSubscription]:
        """列全部外部事件订阅。"""
        docs = await query_all(self.storage.documents, scope, SUBSCRIPTION_COLLECTION)
        return [subscription_from_body(d.body) for d in docs]

    async def list_assignments(self, scope: Any, *,
                               seat_id: SeatId | None = None) -> list[AssignmentRecord]:
        """列交办记录（可按席位筛），按派出先后排序。"""
        where = None if seat_id is None else {"seat_id": str(seat_id)}
        docs = await query_all(self.storage.documents, scope, ASSIGNMENT_COLLECTION,
                               where=where, order_by="seq")
        return [assignment_from_body(d.body) for d in docs]

    async def get_assignment(self, scope: Any,
                             assignment_id: AssignmentId) -> tuple[AssignmentRecord, int] | None:
        """读单件交办与版本号。"""
        doc = await self.storage.documents.get(scope, ASSIGNMENT_COLLECTION, str(assignment_id))
        return None if doc is None else (assignment_from_body(doc.body), doc.version)

    async def list_approvals(self, scope: Any) -> list[OrgApprovalRecord]:
        """列组织审批记录。"""
        docs = await query_all(self.storage.documents, scope, APPROVAL_COLLECTION)
        return [approval_from_body(d.body) for d in docs]

    async def get_approval(self, scope: Any,
                           approval_id: str) -> tuple[OrgApprovalRecord, int] | None:
        """读单条审批记录与版本号。"""
        doc = await self.storage.documents.get(scope, APPROVAL_COLLECTION, approval_id)
        return None if doc is None else (approval_from_body(doc.body), doc.version)

    async def put_approval(self, scope: Any, rec: OrgApprovalRecord, *,
                           expected_version: int | None,
                           label: Label = OWNER_LABEL) -> OrgApprovalRecord:
        """在事务里写一条审批记录。"""
        async with self.storage.unit_of_work(scope) as uow:
            await uow.documents.put(
                scope, APPROVAL_COLLECTION, rec.approval_id, approval_to_body(rec),
                label=label, expected_version=expected_version,
            )
        return rec


__all__ = [
    "APPROVAL_COLLECTION",
    "ASSIGNMENT_COLLECTION",
    "GOAL_COLLECTION",
    "PROFILE_COLLECTION",
    "PROFILE_DOC_ID",
    "RULE_COLLECTION",
    "SEAT_COLLECTION",
    "SUBSCRIPTION_COLLECTION",
    "ApprovalState",
    "AssignmentRecord",
    "OrgApprovalRecord",
    "OrgDocuments",
    "OrgProfileDoc",
    "approval_from_body",
    "approval_to_body",
    "assignment_from_body",
    "assignment_to_body",
    "goal_from_body",
    "goal_to_body",
    "profile_from_body",
    "profile_to_body",
    "query_all",
    "rule_from_body",
    "rule_to_body",
    "seat_from_body",
    "seat_to_body",
    "subscription_from_body",
    "subscription_to_body",
]
