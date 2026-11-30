"""运行器：时间线、追问、魂检查、跳过、收尾、重复。"""

from __future__ import annotations

import pytest

from evals.harness.runner import SoulNotDefault, needs_clock, run_scenario, run_suite, timeline
from tests.evals.builders import scenario
from tests.evals.fake_butler import FakeButler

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
