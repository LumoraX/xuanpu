"""组织上下文的公开协议与值类型（W4-0 契约稿第 6.1 节，冻结；真实现：O2）。

只在主人是组织（``OwnerProfile.kind == "organization"``）时可用：席位、目标、派到席位的交办。
所有带 ``org_scope`` 的方法先核主人是组织，个人主人调用抛 ``InvalidRequestError``；作用域的执行者是
主人本人（``Actor("owner", ...)``）时，必须是这家组织的唯一管理员，否则抛 ``NotOrgAdminError``。
假实现是 ``tests/fakes/organization.py::FakeOrganizationApi``，契约在
``tests/contracts/organization_suite.py``。旧形态的 ``collaboration``、``approvals`` 等子包不受影响。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NewType, Protocol

from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from datetime import date, datetime

    from server.kernel.federation.ports import BindingId
    from server.kernel.scope import Label, OwnerId, Scope

SeatId = NewType("SeatId", str)
"""席位标识：``seat_`` 加 ULID。"""

GoalId = NewType("GoalId", str)
"""目标标识：``goal_`` 加 ULID。"""

AssignmentId = NewType("AssignmentId", str)
"""交办标识：``asg_`` 加 ULID。"""

SeatHolderKind = Literal["member", "artisan", "assisted"]
"""谁坐席位：成员坐 / 匠人坐 / 匠人起草加成员复核。"""

AssignmentState = Literal["dispatched", "accepted", "declined", "reschedule_requested",
                          "draft_ready", "pending_acceptance", "completed", "cancelled"]
"""交办的状态。"""

MemberUpdateState = Literal["accepted", "declined", "reschedule_requested"]
"""成员经互联回传的交办进展状态。"""

ArtisanDecision = Literal["approved", "rejected", "deliverable"]
"""匠人提交的结论类型：审批通过、审批拒绝或一般办事交付物。"""


@dataclass(frozen=True)
class AcceptanceResult:
    """``SeatAcceptance`` 代码验收结果。"""

    accepted: bool
    reasons: tuple[str, ...]
    escalate_to_admin: bool

MAX_ACTIVE_GOALS = 5
"""同时生效的目标最多几条（ADR 0032 第 15 条）。"""


@dataclass(frozen=True)
class Seat:
    """组织里的一个席位：派活派给席位，不派给人。"""

    seat_id: SeatId
    name: str
    """如「报销审核」「合同初审」。"""
    responsibility: str
    """管什么（≤ 200 字）。"""
    sla_hours: int
    """多久要回（1–720）。"""
    permissions: tuple[str, ...]
    """允许的组织命令或审批类别。"""
    holder_kind: SeatHolderKind
    member_binding_id: BindingId | None
    """``member`` / ``assisted`` 必填。"""
    artisan_id: str | None
    """``artisan`` / ``assisted`` 必填。"""
    is_approver: bool = False
    """是否为审批席位。"""


@dataclass(frozen=True)
class Goal:
    """组织目标；同时生效最多 5 条。"""

    goal_id: GoalId
    title: str
    """目标是什么（≤ 120 字）。"""
    why: str
    """为什么（≤ 300 字）。"""
    deadline: date
    responsible_seat_id: SeatId
    criteria: str | None
    """怎么算达成（可以不写，ADR 0032 第 15 条）。"""
    priority: int
    """1..5，越小越优先。"""
    state: Literal["active", "retired"]


@dataclass(frozen=True)
class Assignment:
    """派到一个席位的一件交办。"""

    assignment_id: AssignmentId
    seat_id: SeatId
    commission_id: str | None
    brief: str
    state: AssignmentState
    due_at: datetime | None
    artifact_ids: tuple[str, ...] = ()
    outcome_summary: str | None = None


class OrganizationApi(Protocol):
    """组织玄圃的席位、目标与交办。"""

    async def create_organization(self, creator_scope: Scope, *, display_name: str,
                                  locale: str, timezone: str) -> OwnerId:
        """个人主人新建一家组织玄圃，自己成为唯一管理员；交回组织的主人 id。

        Raises:
            InvalidRequestError: 创建者不是个人主人，或名字为空。
        """
        ...

    async def list_seats(self, org_scope: Scope) -> list[Seat]:
        """全部席位，按名字排。"""
        ...

    async def upsert_seat(self, org_scope: Scope, seat: Seat) -> Seat:
        """按 ``seat_id`` 新建或改一个席位；坐席字段与 ``holder_kind`` 不一致抛 ``InvalidRequestError``。"""
        ...

    async def handover_seat(self, org_scope: Scope, seat_id: SeatId, *,
                            holder_kind: SeatHolderKind,
                            member_binding_id: BindingId | None,
                            artisan_id: str | None) -> Seat:
        """给席位换负责方；派给它的交办与历史都留着。没有这个席位抛 ``NotFoundError``。"""
        ...

    async def active_goals(self, org_scope: Scope) -> list[Goal]:
        """生效中的目标，按优先级排。"""
        ...

    async def goals_for_member(self, org_scope: Scope, binding_id: BindingId) -> list[Goal]:
        """生效中、且负责席位当前由这位成员（``member`` 或 ``assisted``）坐的目标；成员看不到无关目标。"""
        ...

    async def set_goal(self, org_scope: Scope, goal: Goal) -> Goal:
        """新建或改一条目标；生效已满 5 条时再新建抛 ``QuotaExceededError``。"""
        ...

    async def retire_goal(self, org_scope: Scope, goal_id: GoalId) -> Goal:
        """停用一条目标；没有抛 ``NotFoundError``。"""
        ...

    async def dispatch_to_seat(self, org_scope: Scope, *, seat_id: SeatId, brief: str,
                               commission_id: str | None, due_at: datetime | None) -> Assignment:
        """派一件交办到席位（状态 ``dispatched``）；没有这个席位抛 ``NotFoundError``。"""
        ...

    async def assignments(self, org_scope: Scope, *,
                          seat_id: SeatId | None = None) -> list[Assignment]:
        """交办列表（可按席位筛），按派出先后。"""
        ...

    async def record_member_update(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        state: MemberUpdateState,
        proposed_due_at: datetime | None = None,
        note: str = "",
    ) -> Assignment:
        """记录成员经互联回传的接单、推辞或商量改期回执。"""
        ...

    async def record_member_delivery(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        outcome_summary: str,
        artifact_ids: tuple[str, ...] = (),
    ) -> Assignment:
        """记录成员交付成果并结案。"""
        ...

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
        """``assisted`` 席位匠人提交初稿：过初验后转 ``draft_ready`` 并送复核成员。"""
        ...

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
        """匠人坐席提交结果，必须经 ``SeatAcceptance`` 代码验收通过才可 ``completed``。"""
        ...

    async def resolve_escalated_assignment(
        self,
        org_scope: Scope,
        assignment_id: AssignmentId,
        *,
        approved: bool,
        summary: str = "",
    ) -> Assignment:
        """组织唯一管理员亲手拍板被升级的 ``pending_acceptance`` 交办。"""
        ...


__all__ = [
    "MAX_ACTIVE_GOALS", "AcceptanceResult", "ArtisanDecision", "Assignment", "AssignmentId",
    "AssignmentState", "Goal", "GoalId", "MemberUpdateState", "OrganizationApi", "Seat",
    "SeatHolderKind", "SeatId",
]
