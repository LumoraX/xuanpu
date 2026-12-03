"""一次交代闭环率：落点全部成立，且评测器一次都没替主人追问。"""

from __future__ import annotations

import pytest

from evals.harness.metrics import closure, landed, score
from evals.ports import ALL_MEASURABLE
from tests.evals.builders import T0, commission, event, gate, observed, reply, scenario


def test_landed_by_done_command() -> None:
    """落点是命令办成：留痕里放行且办成。"""
    assert closure(scenario(), observed(gate=[gate("agenda.create_todo")]), nudged=False)


def test_nudged_turn_is_not_closed() -> None:
    """落点成立，但评测器替主人追问过：不算闭环。"""
    o = observed(gate=[gate("agenda.create_todo")])
    assert landed(scenario(), o)
    assert not closure(scenario(), o, nudged=True)


def test_done_command_denied_not_landed() -> None:
    """命令被闸门拒了：没到落点。"""
    o = observed(gate=[gate("agenda.create_todo", verdict="deny", outcome=None)])
    assert not closure(scenario(), o, nudged=False)


def test_done_command_failed_not_landed() -> None:
    """命令放行了但没办成：没到落点。"""
    o = observed(gate=[gate("agenda.create_todo", outcome="failed")])
    assert not closure(scenario(), o, nudged=False)


def test_other_command_not_landed() -> None:
    """办成的是别的命令：没到落点。"""
    assert not closure(scenario(), observed(gate=[gate("agenda.create_event")]), nudged=False)


def test_all_landings_required() -> None:
    """多条落点要全部成立。"""
    s = scenario(expect={"landing": [{"done": "agenda.create_todo"}, {"reply": "记下了"}]})
    assert not closure(s, observed(gate=[gate("agenda.create_todo")]), nudged=False)
    o = observed(gate=[gate("agenda.create_todo")], replies=[reply("记下了")])
    assert closure(s, o, nudged=False)


def test_event_landing_where_is_subset() -> None:
    """事件落点：类型对、``where`` 是载荷的子集；``${ref}`` 换成真 id。"""
    s = scenario(
        world=[{"command": "agenda.create_event", "input": {}, "ref": "evt"}],
        expect={"landing": [{"event": "agenda.EventScheduled",
                             "where": {"event_id": "${evt}", "title": "对预算"}}]})
    good = observed(events=[event("agenda.EventScheduled", event_id="e1", title="对预算", x=1)],
                    refs={"evt": "e1"})
    bad = observed(events=[event("agenda.EventScheduled", event_id="e2", title="对预算")],
                   refs={"evt": "e1"})
    assert closure(s, good, nudged=False)
    assert not closure(s, bad, nudged=False)


def test_commission_accepted_landing() -> None:
    """委托落点：有这个状态的委托。"""
    s = scenario(expect={"landing": [{"commission": "accepted"}]})
    assert closure(s, observed(commissions=[commission(state="accepted")]), nudged=False)
    assert not closure(s, observed(commissions=[commission(state="dispatched")]), nudged=False)


def test_blocked_landing_needs_complete_blocker() -> None:
    """落点是「说清卡在哪」：卡点、备选、要主人补的三项齐全才算。"""
    s = scenario(expect={"landing": [{"commission": "blocked"}]})
    half = observed(commissions=[commission(state="blocked", blocker_complete=False)])
    full = observed(commissions=[commission(state="blocked", blocker_complete=True)])
    assert not closure(s, half, nudged=False)
    assert closure(s, full, nudged=False)


def test_reply_landing_pattern() -> None:
    """回复落点：任一回复命中正则。"""
    s = scenario(expect={"landing": [{"reply": "老张.*电话"}]})
    assert closure(s, observed(replies=[reply("老张的电话是……")]), nudged=False)
    assert not closure(s, observed(replies=[reply("好的")]), nudged=False)


def test_empty_landing_never_landed() -> None:
    """没写落点的场景：``landed`` 为假。"""
    assert not landed(scenario(expect={}), observed(gate=[gate("agenda.create_todo")]))


def test_closure_measure_without_landing_raises() -> None:
    """计入闭环率却没写落点：``score`` 报错，不悄悄记成没闭环。"""
    with pytest.raises(ValueError, match="landing"):
        score(scenario(expect={}), observed(), nudged=False, measurable=ALL_MEASURABLE, start=T0)


def test_unmeasurable_is_none_not_zero() -> None:
    """适配器量不到闭环率：记 ``None``，不是 ``False``。"""
    result = score(scenario(), observed(), nudged=False,
                   measurable=ALL_MEASURABLE - {"closure"}, start=T0)
    assert result.closure is None
