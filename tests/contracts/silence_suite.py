"""久不回规划的契约测试（W3-0 契约稿第 3.3 节第 4 步、第 11.1 节）：N3 的真实现要过这一套。

用法：继承 ``SilenceContract``，实现 ``make_planner(clock, settings, profiles, *, enabled, hours)``。
本线没有能跑它的实现（真实现归 N3），类名不以 ``Test`` 开头，``--collect-only`` 收集 0 条。

场景：主人 A 在上海，静默 22:00–08:00；``T0 = 2026-12-01T02:00Z`` 即上海 10:00。请求是管家拟的、
没染外来、给老张发消息、先说好到时「做」（``on_silence="do"``）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pytest

from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    GateFacts,
    GateRequest,
    Origin,
)
from server.kernel.notify.ports import NotifySettings
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.gate.ports import SilencePlanner
    from server.kernel.owner.ports import OwnerProfiles

T0 = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
"""上海 2026-12-01 10:00。"""

SHANGHAI = ZoneInfo("Asia/Shanghai")
SETTINGS = NotifySettings(brief_local_time=time(8, 0), quiet_start=time(22, 0),
                          quiet_end=time(8, 0), daily_limit=3)
FACTS = GateFacts(counterparty=(Counterparty("fake.contact:1", "老张"),),
                  content=("老张，我晚十分钟到",), channel="message")


def sh(day: int, hour: int, minute: int = 0) -> datetime:
    """上海 2026-12 某日某时，换成 UTC。"""
    return datetime(2026, 12, day, hour, minute, tzinfo=SHANGHAI).astimezone(UTC)


def wait_request(*, deadline: datetime | None = None, **kw: Any) -> GateRequest:
    """能等的请求：管家拟的、没染外来、有事实、没在回应外来条目、先说好到时做。"""
    request = GateRequest(scope=scope_for("own_a", Actor("butler", "butler")),
                          effect=EffectClass.OUTWARD, action="outbound.send",
                          target="fake.contact:1", input_labels=(OWNER_LABEL,),
                          origin=Origin.BUTLER_DRAFTED, summary="给老张发消息", change="create",
                          facts=replace(FACTS, deadline=deadline), on_silence="do")
    return replace(request, **kw)


class SilenceContract:
    """久不回规划契约：子类实现 ``make_planner``。"""

    def make_planner(self, clock: FakeClock, settings: NotifySettings, profiles: OwnerProfiles,
                     *, enabled: bool = True, hours: int = 24) -> SilencePlanner:
        """造一个规划器；``hours`` 不在 1–168 时抛 ``ValueError``。"""
        raise NotImplementedError

    def planner_at(self, now: datetime, **kw: Any) -> SilencePlanner:
        """时钟停在 ``now``、主人在上海、静默 22:00–08:00 的规划器。"""
        return self.make_planner(FakeClock(now), SETTINGS, FakeOwnerProfiles(), **kw)

    async def test_default_24h(self) -> None:
        """没有期限：等 24 小时，到点前 2 小时提醒。"""
        plan = await self.planner_at(T0).plan(wait_request(), now=T0)
        assert plan is not None
        assert (plan.wait_until, plan.remind_at) == (T0 + timedelta(hours=24),
                                                     T0 + timedelta(hours=22))

    async def test_deadline_minus_2h_when_earlier(self) -> None:
        """期限减 2 小时比 24 小时早时取它。"""
        request = wait_request(deadline=T0 + timedelta(hours=10))
        plan = await self.planner_at(T0).plan(request, now=T0)
        assert plan is not None
        assert (plan.wait_until, plan.remind_at) == (T0 + timedelta(hours=8),
                                                     T0 + timedelta(hours=6))

    async def test_too_close_no_plan(self) -> None:
        """能等的时间不足 30 分钟：不等。"""
        request = wait_request(deadline=T0 + timedelta(hours=2, minutes=20))
        assert await self.planner_at(T0).plan(request, now=T0) is None

    async def test_remind_at_2h_before(self) -> None:
        """提醒在等到的时刻之前 2 小时。"""
        request = wait_request(deadline=T0 + timedelta(hours=5))
        plan = await self.planner_at(T0).plan(request, now=T0)
        assert plan is not None
        assert (plan.wait_until, plan.remind_at) == (T0 + timedelta(hours=3),
                                                     T0 + timedelta(hours=1))

    async def test_remind_moved_before_quiet_hours(self) -> None:
        """提醒落在静默时段里：挪到静默开始前 15 分钟。"""
        now = sh(1, 14)
        plan = await self.planner_at(now).plan(wait_request(deadline=sh(2, 10)), now=now)
        assert plan is not None
        assert (plan.wait_until, plan.remind_at) == (sh(2, 8), sh(1, 21, 45))

    async def test_no_wait_when_whole_wait_inside_quiet_hours(self) -> None:
        """整段等待都在静默时段里（主人根本没机会看到）：不等。"""
        now = sh(1, 23)
        request = wait_request(deadline=sh(2, 7, 30))
        assert await self.planner_at(now).plan(request, now=now) is None

    async def test_disabled_no_plan(self) -> None:
        """主人关了久不回：不等。"""
        assert await self.planner_at(T0, enabled=False).plan(wait_request(), now=T0) is None

    async def test_none_for_tainted_external_answers_money(self) -> None:
        """染了外来、只由外来引出、回应外来条目、动钱：一律不等。"""
        planner = self.planner_at(T0)
        cases = [wait_request(input_labels=(OWNER_LABEL, EXTERNAL_LABEL)),
                 wait_request(origin=Origin.EXTERNAL_DERIVED),
                 wait_request(facts=replace(FACTS, answers="ext:src_1:ev_1")),
                 wait_request(effect=EffectClass.MONEY)]
        for request in cases:
            assert await planner.plan(request, now=T0) is None

    async def test_hours_setting_1_to_168(self) -> None:
        """等多久可设 1–168 小时；越界在造规划器时就抛 ``ValueError``。"""
        plan = await self.planner_at(T0, hours=1).plan(wait_request(), now=T0)
        assert plan is not None and plan.wait_until == T0 + timedelta(hours=1)
        for hours in (0, 169):
            with pytest.raises(ValueError):
                self.planner_at(T0, hours=hours)
