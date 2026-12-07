"""组织上下文的契约套件（W4-0 契约稿第 6.1、11 节）：假实现在 W4-0 跑，O2 的真实现继承同一个类再跑一遍。

用法：继承 ``OrganizationContract``，实现钩子 ``make_organization_api()``：交回 ``OrganizationApi``，
个人主人 ``own_a``、``own_b`` 已经建好（活跃）。组织由 ``own_a`` 经 ``create_organization`` 新建，
组织作用域按契约稿第 2 节的「组织管理员作用域」直接构造。

「匠人坐席未经管家验收不结案」要等 O2 给交办加上状态推进的方法后再补进本套件（契约稿第 14 节；
已登记为 O2 设计稿第 8 节的契约变更请求）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

import pytest

from server.contexts.organization.api import Goal, GoalId, Seat, SeatId
from server.kernel.errors import InvalidRequestError, NotFoundError, QuotaExceededError
from server.kernel.federation.ports import BindingId
from server.kernel.scope import Actor, NotOrgAdminError
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.contexts.organization.api import OrganizationApi, SeatHolderKind
    from server.kernel.scope import OwnerId, Scope

A = scope_for("own_a")
DUE = datetime(2026, 12, 31, 9, tzinfo=UTC)


def seat(seat_id: str, *, holder: SeatHolderKind = "member", binding: str | None = "bnd_1",
         artisan: str | None = None, name: str = "报销审核") -> Seat:
    """造一个席位：缺省由成员 ``bnd_1`` 坐。"""
    return Seat(SeatId(seat_id), name, "审核每一笔报销", 24, ("approval.expense",), holder,
                BindingId(binding) if binding else None, artisan)


def goal(goal_id: str, seat_id: str, *, priority: int = 3, title: str = "季度营收") -> Goal:
    """造一条生效的目标。"""
    return Goal(GoalId(goal_id), title, "活下去", date(2027, 3, 31), SeatId(seat_id), None,
                priority, "active")


class OrganizationContract:
    """``OrganizationApi`` 的契约。"""

    def make_organization_api(self) -> OrganizationApi:
        """造被测实现（见模块说明）。"""
        raise NotImplementedError

    async def _org(self) -> tuple[OrganizationApi, Scope]:
        """``own_a`` 建一家组织，交回实现与管理员作用域。"""
        api = self.make_organization_api()
        org_id = await api.create_organization(A, display_name="某组织", locale="zh-CN",
                                               timezone="Asia/Shanghai")
        return api, scope_for(str(org_id), Actor("owner", "own_a"))

    async def test_person_cannot_use_org_methods(self) -> None:
        """个人主人调组织接口报错；组织不能再建组织；名字不能为空。"""
        api, org = await self._org()
        assert org.owner_id.startswith("own_")
        with pytest.raises(InvalidRequestError, match="只能在组织玄圃里调用"):
            await api.list_seats(A)
        with pytest.raises(InvalidRequestError):
            await api.active_goals(scope_for("own_b"))
        with pytest.raises(InvalidRequestError):
            await api.create_organization(org, display_name="子组织", locale="zh-CN",
                                          timezone="Asia/Shanghai")
        with pytest.raises(InvalidRequestError):
            await api.create_organization(A, display_name=" ", locale="zh-CN",
                                          timezone="Asia/Shanghai")

    async def test_only_the_admin_may_act_as_owner(self) -> None:
        """创建者是唯一管理员；别的个人以主人身份切进来抛 ``not_org_admin``（403）。"""
        api, org = await self._org()
        assert await api.upsert_seat(org, seat("seat_1")) == seat("seat_1")
        intruder = scope_for(org.owner_id, Actor("owner", "own_b"))
        with pytest.raises(NotOrgAdminError) as caught:
            await api.upsert_seat(intruder, seat("seat_2"))
        assert (caught.value.code, caught.value.status) == ("not_org_admin", 403)
        with pytest.raises(NotOrgAdminError):
            await api.list_seats(intruder)
        assert [s.seat_id for s in await api.list_seats(org)] == ["seat_1"]

    async def test_at_most_five_active_goals(self) -> None:
        """生效目标满 5 条再新建抛 ``QuotaExceededError``；改已有的、停一条后再建都行。"""
        api, org = await self._org()
        await api.upsert_seat(org, seat("seat_1"))
        for i in range(5):
            await api.set_goal(org, goal(f"goal_{i}", "seat_1", priority=5 - i))
        with pytest.raises(QuotaExceededError):
            await api.set_goal(org, goal("goal_5", "seat_1"))
        changed = await api.set_goal(org, goal("goal_0", "seat_1", priority=1, title="改了"))
        assert changed.title == "改了"
        retired = await api.retire_goal(org, GoalId("goal_1"))
        assert retired.state == "retired"
        await api.set_goal(org, goal("goal_5", "seat_1", priority=2))
        active = await api.active_goals(org)
        assert len(active) == 5 and "goal_1" not in [g.goal_id for g in active]
        assert [g.priority for g in active] == sorted(g.priority for g in active)
        with pytest.raises(NotFoundError):
            await api.retire_goal(org, GoalId("goal_nope"))

    async def test_member_sees_only_goals_of_own_seats(self) -> None:
        """成员只看到自己所坐席位的生效目标；席位换人后跟着换。"""
        api, org = await self._org()
        await api.upsert_seat(org, seat("seat_1", binding="bnd_1"))
        await api.upsert_seat(org, seat("seat_2", binding="bnd_2", name="合同初审"))
        await api.upsert_seat(org, seat("seat_3", holder="artisan", binding=None,
                                        artisan="writer", name="周报"))
        for gid, sid in (("goal_1", "seat_1"), ("goal_2", "seat_2"), ("goal_3", "seat_3")):
            await api.set_goal(org, goal(gid, sid))
        await api.set_goal(org, goal("goal_4", "seat_1"))
        await api.retire_goal(org, GoalId("goal_4"))
        assert [g.goal_id for g in await api.goals_for_member(org, BindingId("bnd_1"))] == [
            "goal_1"]
        await api.handover_seat(org, SeatId("seat_1"), holder_kind="assisted",
                                member_binding_id=BindingId("bnd_2"), artisan_id="writer")
        assert await api.goals_for_member(org, BindingId("bnd_1")) == []
        assert sorted(g.goal_id for g in await api.goals_for_member(org, BindingId("bnd_2"))) == [
            "goal_1", "goal_2"]

    async def test_handover_keeps_history(self) -> None:
        """席位换人：之前派给它的交办都还在、状态不变；换到的负责方生效。"""
        api, org = await self._org()
        await api.upsert_seat(org, seat("seat_1"))
        first = await api.dispatch_to_seat(org, seat_id=SeatId("seat_1"), brief="审 12 月报销",
                                           commission_id=None, due_at=DUE)
        second = await api.dispatch_to_seat(org, seat_id=SeatId("seat_1"), brief="审差旅",
                                            commission_id="com_1", due_at=None)
        assert (first.state, first.due_at, second.commission_id) == ("dispatched", DUE, "com_1")
        moved = await api.handover_seat(org, SeatId("seat_1"), holder_kind="artisan",
                                        member_binding_id=None, artisan_id="auditor")
        assert (moved.holder_kind, moved.member_binding_id, moved.artisan_id) == (
            "artisan", None, "auditor")
        kept = await api.assignments(org, seat_id=SeatId("seat_1"))
        assert [a.assignment_id for a in kept] == [first.assignment_id, second.assignment_id]
        assert all(a.state == "dispatched" for a in kept)
        assert (await api.list_seats(org))[0].artisan_id == "auditor"

    async def test_seat_rules(self) -> None:
        """坐席字段与 ``holder_kind`` 不一致是请求错误；派给、交接不存在的席位抛 ``NotFoundError``。"""
        api, org = await self._org()
        with pytest.raises(InvalidRequestError):
            await api.upsert_seat(org, seat("seat_1", binding=None))
        with pytest.raises(InvalidRequestError):
            await api.upsert_seat(org, seat("seat_1", holder="artisan"))
        with pytest.raises(NotFoundError):
            await api.dispatch_to_seat(org, seat_id=SeatId("seat_x"), brief="b",
                                       commission_id=None, due_at=None)
        with pytest.raises(NotFoundError):
            await api.handover_seat(org, SeatId("seat_x"), holder_kind="artisan",
                                    member_binding_id=None, artisan_id="writer")
        org_id: OwnerId = org.owner_id
        assert await api.assignments(scope_for(str(org_id), Actor("owner", "own_a"))) == []
