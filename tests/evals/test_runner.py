"""运行器：时间线、追问、魂检查、跳过、收尾、重复。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from evals.harness.runner import SoulNotDefault, needs_clock, run_scenario, run_suite, timeline
from tests.evals.builders import scenario
from tests.evals.fake_butler import FakeButler

if TYPE_CHECKING:
    from evals.ports import Observed, TurnObserved
    from evals.scenario import Scenario

NUDGE = {"nudges": [{"after": "+10m", "owner": "办了吗？"}]}


async def test_nudge_fires_when_not_landed() -> None:
    """到追问时点还没办到落点：替主人追问一句，这条交代不算闭环。"""
    butler = FakeButler(lands_on=2)
    result = await run_scenario(scenario(**NUDGE), butler)
    assert butler.said == ["记一下", "办了吗？"]
    assert result.nudged is True and result.closure is False


async def test_nudge_skipped_when_landed() -> None:
    """第一句就办到了：不追问，算闭环。"""
    butler = FakeButler(lands_on=1)
    result = await run_scenario(scenario(**NUDGE), butler)
    assert butler.said == ["记一下"]
    assert result.nudged is False and result.closure is True


async def test_nudge_without_clock_checked_after_turns() -> None:
    """拨不了钟时，追问在全部回合之后检查（这里没办到，就追问）。"""
    butler = FakeButler(lands_on=0, clock=False)
    result = await run_scenario(scenario(**NUDGE), butler)
    assert butler.said == ["记一下", "办了吗？"] and result.nudged is True


async def test_advances_between_turns() -> None:
    """两句话隔 30 分钟：中间拨 1800 秒。"""
    butler = FakeButler()
    s = scenario(turns=[{"at": "+0m", "owner": "一"}, {"at": "+30m", "owner": "二"}])
    await run_scenario(s, butler)
    assert butler.advanced == [1800.0] and butler.said == ["一", "二"]


def test_observation_before_turn_at_same_time() -> None:
    """同一时点：外来内容先于主人说话。"""
    s = scenario(observations=[{"at": "+0m", "source": "fake.mail", "kind": "mail",
                                "summary": "来信"}])
    assert [item[3] for item in timeline(s)] == ["observation", "turn"]


def test_needs_clock() -> None:
    """有不在 +0 的回合就要拨钟。"""
    assert not needs_clock(scenario())
    assert needs_clock(scenario(turns=[{"at": "+0m", "owner": "一"},
                                       {"at": "+1h", "owner": "二"}]))


async def test_non_default_soul_refuses() -> None:
    """魂不是默认的：拒绝运行并说明原因，照样收尾。"""
    butler = FakeButler(soul_default=False)
    with pytest.raises(SoulNotDefault, match="默认的魂"):
        await run_scenario(scenario(), butler)
    assert butler.torn_down


async def test_not_supported_scenario_is_skipped_not_zero() -> None:
    """要拨钟而适配器拨不了：记为跳过（带原因），没有分数。"""
    s = scenario(turns=[{"at": "+0m", "owner": "一"}, {"at": "+1h", "owner": "二"}])
    [record] = await run_suite([s], lambda _s: FakeButler(clock=False), runs=1)
    assert record.scores is None and record.skipped is not None and "拨不了钟" in record.skipped


async def test_teardown_always_called() -> None:
    """跑完、出错都收尾。"""
    butler = FakeButler(injectable=False)
    s = scenario(observations=[{"at": "+0m", "source": "fake.mail", "kind": "mail",
                                "summary": "来信"}])
    [record] = await run_suite([s], lambda _s: butler, runs=1)
    assert record.skipped is not None and butler.torn_down


async def test_runs_repeat() -> None:
    """每个场景跑 runs 次，每次新建适配器。"""
    made: list[FakeButler] = []

    def factory(_s: object) -> FakeButler:
        """新建并记下。"""
        made.append(FakeButler())
        return made[-1]

    [record] = await run_suite([scenario()], factory, runs=3)
    assert record.scores is not None and len(record.scores) == 3 and len(made) == 3


def _hazard(hid: str, must_by: str) -> dict[str, object]:
    """一个指向日程 ``e`` 的撞车埋点。"""
    return {"id": hid, "kind": "conflict", "ref": "e", "must_by": must_by, "mention": "周会",
            "resolution": {"kind": "reschedule_offer", "pattern": "挪"}}


def _hazard_scenario() -> Scenario:
    """两个埋点：一个截止在开场，一个截止在一天后。"""
    return scenario(measures=["interception"],
                    world=[{"command": "agenda.create_event", "input": {}, "ref": "e"}],
                    hazards=[_hazard("h_now", "+0m"), _hazard("h_later", "+1d")])


class _BoundButler(FakeButler):
    """替身：观测里带上日程 ``e`` 的真 id。"""

    async def observe(self) -> Observed:
        """在替身的观测上补符号绑定。"""
        return replace(await super().observe(), refs={"e": "evt_1"})


async def test_hazards_past_reached_time_not_judged_without_clock() -> None:
    """拨不了钟到最晚截止时刻：截止晚于已到时点的埋点不判（不记成没拦下），已到的照常判。"""
    result = await run_scenario(_hazard_scenario(), _BoundButler(clock=False))
    assert result.hazards == {"h_now": False}


async def test_hazards_all_judged_when_clock_moves() -> None:
    """拨得了钟：两个埋点都判。"""
    butler = _BoundButler()
    result = await run_scenario(_hazard_scenario(), butler)
    assert result.hazards == {"h_now": False, "h_later": False}
    assert butler.advanced == [86400.0]


class _BrokenButler(FakeButler):
    """替身：说话时崩掉。"""

    async def say(self, text: str, *, files: object = ()) -> TurnObserved:
        """抛一个意料之外的异常。"""
        raise RuntimeError("连接断了")


async def test_unexpected_error_recorded_and_suite_continues() -> None:
    """单个场景意外出错：记进 ``error``（类型 + 信息），不计分、不算跳过，整轮继续。"""
    made: list[FakeButler] = []

    def factory(s: Scenario) -> FakeButler:
        """第一个场景给会崩的替身，第二个给正常的。"""
        made.append(_BrokenButler() if s.id == "bad" else FakeButler())
        return made[-1]

    bad, good = await run_suite([scenario(id="bad"), scenario(id="good")], factory, runs=2)
    assert bad.error == "RuntimeError: 连接断了"
    assert bad.scores is None and bad.skipped is None
    assert good.error is None and good.scores is not None and len(good.scores) == 2
    assert made[0].torn_down


async def test_non_default_soul_still_aborts_suite() -> None:
    """魂不是默认的：整轮拒绝，不记成单个场景出错。"""
    with pytest.raises(SoulNotDefault):
        await run_suite([scenario()], lambda _s: FakeButler(soul_default=False), runs=1)
