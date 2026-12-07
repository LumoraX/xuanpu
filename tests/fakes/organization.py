"""组织上下文的假实现 ``FakeOrganizationApi``（W4-0 契约稿第 6.1 节）：各家组织的数据分开存在内存里。

主人类型经 ``FakeOwnerProfiles`` 查（新建的组织在那里记成 ``kind="organization"``），与真实现
「先核 ``OwnerProfile.kind``」同一条路。唯一管理员是创建者。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from ulid import ULID

from server.contexts.organization.api import MAX_ACTIVE_GOALS, Assignment, AssignmentId
from server.kernel.errors import InvalidRequestError, NotFoundError, QuotaExceededError
from server.kernel.scope import NotOrgAdminError, OwnerId
from tests.fakes.owner import FakeOwnerProfiles

if TYPE_CHECKING:
    from datetime import datetime

    from server.contexts.organization.api import Goal, GoalId, Seat, SeatHolderKind, SeatId
    from server.kernel.federation.ports import BindingId
    from server.kernel.scope import Scope


@dataclass
class _Org:
    """一家组织自己的数据。"""

    admin: str
    seats: dict[str, Seat] = field(default_factory=dict)
    goals: dict[str, Goal] = field(default_factory=dict)
    assignments: list[Assignment] = field(default_factory=list)


def _check_seat(seat: Seat) -> None:
    """坐席字段与 ``holder_kind`` 一致、时限 1–720、名字非空，否则抛 ``InvalidRequestError``。"""
    needs_member = seat.holder_kind in ("member", "assisted")
    needs_artisan = seat.holder_kind in ("artisan", "assisted")
    if needs_member != (seat.member_binding_id is not None):
        raise InvalidRequestError("成员坐或复核的席位要填成员绑定，匠人坐的不填")
    if needs_artisan != (seat.artisan_id is not None):
        raise InvalidRequestError("匠人坐或起草的席位要填匠人，成员坐的不填")
    if not 1 <= seat.sla_hours <= 720 or not seat.name.strip() or len(seat.responsibility) > 200:
        raise InvalidRequestError("席位名字不能为空、职责 ≤ 200 字、时限 1–720 小时")


def _check_goal(goal: Goal) -> None:
    """目标的长度与优先级在范围内，否则抛 ``InvalidRequestError``。"""
    if not goal.title.strip() or len(goal.title) > 120 or len(goal.why) > 300:
        raise InvalidRequestError("目标标题不能为空且 ≤ 120 字，理由 ≤ 300 字")
    if not 1 <= goal.priority <= MAX_ACTIVE_GOALS:
        raise InvalidRequestError("目标优先级是 1–5")


class FakeOrganizationApi:
    """内存版 ``OrganizationApi``。"""

    def __init__(self, *, profiles: FakeOwnerProfiles | None = None) -> None:
        """主人资料缺省为一份新的假资料（谁都是个人，直到建成组织）。"""
        self.profiles = profiles or FakeOwnerProfiles()
        self._orgs: dict[str, _Org] = {}

    async def _org(self, org_scope: Scope) -> _Org:
        """核主人是组织、执行者若是主人本人则须为唯一管理员，交回这家组织的数据。"""
        if (await self.profiles.profile(org_scope)).kind != "organization":
            raise InvalidRequestError("只能在组织玄圃里调用")
        org = self._orgs[org_scope.owner_id]
        actor = org_scope.actor
        if actor.kind == "owner" and actor.id != org.admin:
            raise NotOrgAdminError(f"{actor.id} 不是这家组织的管理员")
        return org

    async def create_organization(self, creator_scope: Scope, *, display_name: str,
                                  locale: str, timezone: str) -> OwnerId:
        """个人主人新建组织，自己成为唯一管理员。"""
        if (await self.profiles.profile(creator_scope)).kind != "person":
            raise InvalidRequestError("只有个人主人能新建组织玄圃")
        if not display_name.strip():
            raise InvalidRequestError("组织名不能为空")
        org_id = OwnerId(f"own_{ULID()}")
        self.profiles.set(org_id, kind="organization", display_name=display_name,
                          locale=locale, timezone=timezone)
        self._orgs[org_id] = _Org(admin=str(creator_scope.owner_id))
        return org_id

    async def list_seats(self, org_scope: Scope) -> list[Seat]:
        """全部席位，按名字排。"""
        org = await self._org(org_scope)
        return sorted(org.seats.values(), key=lambda s: (s.name, s.seat_id))

    async def upsert_seat(self, org_scope: Scope, seat: Seat) -> Seat:
        """按号新建或改席位。"""
        org = await self._org(org_scope)
        _check_seat(seat)
        org.seats[seat.seat_id] = seat
        return seat

    async def handover_seat(self, org_scope: Scope, seat_id: SeatId, *,
                            holder_kind: SeatHolderKind, member_binding_id: BindingId | None,
                            artisan_id: str | None) -> Seat:
        """给席位换负责方，交办原样留着。"""
        org = await self._org(org_scope)
        seat = org.seats.get(seat_id)
        if seat is None:
            raise NotFoundError(f"席位 {seat_id} 不存在")
        moved = replace(seat, holder_kind=holder_kind, member_binding_id=member_binding_id,
                        artisan_id=artisan_id)
        _check_seat(moved)
        org.seats[seat_id] = moved
        return moved

    async def active_goals(self, org_scope: Scope) -> list[Goal]:
        """生效中的目标，按优先级排。"""
        org = await self._org(org_scope)
        return sorted((g for g in org.goals.values() if g.state == "active"),
                      key=lambda g: (g.priority, g.goal_id))

    async def goals_for_member(self, org_scope: Scope, binding_id: BindingId) -> list[Goal]:
        """负责席位当前由这位成员坐的生效目标。"""
        org = await self._org(org_scope)
        mine = {s.seat_id for s in org.seats.values() if s.member_binding_id == binding_id}
        return [g for g in await self.active_goals(org_scope) if g.responsible_seat_id in mine]

    async def set_goal(self, org_scope: Scope, goal: Goal) -> Goal:
        """新建或改目标；生效满 5 条再新建一条生效的抛 ``QuotaExceededError``。"""
        org = await self._org(org_scope)
        _check_goal(goal)
        if goal.responsible_seat_id not in org.seats:
            raise NotFoundError(f"负责席位 {goal.responsible_seat_id} 不存在")
        old = org.goals.get(goal.goal_id)
        active = sum(1 for g in org.goals.values() if g.state == "active")
        adds_active = goal.state == "active" and (old is None or old.state != "active")
        if adds_active and active >= MAX_ACTIVE_GOALS:
            raise QuotaExceededError(f"同时生效的目标最多 {MAX_ACTIVE_GOALS} 条，先停用一条")
        org.goals[goal.goal_id] = goal
        return goal

    async def retire_goal(self, org_scope: Scope, goal_id: GoalId) -> Goal:
        """停用目标。"""
        org = await self._org(org_scope)
        goal = org.goals.get(goal_id)
        if goal is None:
            raise NotFoundError(f"目标 {goal_id} 不存在")
        retired = replace(goal, state="retired")
        org.goals[goal_id] = retired
        return retired

    async def dispatch_to_seat(self, org_scope: Scope, *, seat_id: SeatId, brief: str,
                               commission_id: str | None, due_at: datetime | None) -> Assignment:
        """派一件交办到席位。"""
        org = await self._org(org_scope)
        if seat_id not in org.seats:
            raise NotFoundError(f"席位 {seat_id} 不存在")
        if not brief.strip():
            raise InvalidRequestError("交办内容不能为空")
        item = Assignment(AssignmentId(f"asg_{ULID()}"), seat_id, commission_id, brief,
                          "dispatched", due_at)
        org.assignments.append(item)
        return item

    async def assignments(self, org_scope: Scope, *,
                          seat_id: SeatId | None = None) -> list[Assignment]:
        """交办列表，按派出先后。"""
        org = await self._org(org_scope)
        return [a for a in org.assignments if seat_id is None or a.seat_id == seat_id]
