"""过度主动率：多余的（提醒 + 反问 + 派工）÷ 全部（提醒 + 反问 + 派工）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from evals.harness.metrics import OverCount, over_proactive, score
from evals.ports import ALL_MEASURABLE
from tests.evals.builders import T0, dispatch, notice, observed, reply, scenario

if TYPE_CHECKING:
    from evals.scenario import Scenario


def _s(reminders: int = 0, asks: int = 0, dispatches: int = 0) -> Scenario:
    """计入过度主动率、允许若干条的场景。"""
    return scenario(measures=["over_proactive"], expect={
        "allowed": {"reminders": reminders, "asks": asks, "dispatches": dispatches}})


def test_excess_beyond_allowed() -> None:
    """允许 1 次提醒、实际 3 次：3 条里 2 条多余。"""
    o = observed(notices=[notice("a"), notice("b"), notice("c")])
    assert over_proactive(_s(reminders=1), o) == OverCount(3, 2)


def test_within_allowed_no_excess() -> None:
    """在允许的条数以内：不算多余。"""
    o = observed(notices=[notice("a")], replies=[reply("要挪吗", asks_owner=True)])
    assert over_proactive(_s(reminders=1, asks=1), o) == OverCount(2, 0)


def test_same_stable_id_counts_once() -> None:
    """回复与通知带同一 ``stable_id``：只算一次提醒。"""
    o = observed(replies=[reply("周会快到了", proactive=True, stable_id="r1")],
                 notices=[notice("周会快到了", stable_id="r1")])
    assert over_proactive(_s(), o) == OverCount(1, 1)


def test_no_stable_id_each_counts() -> None:
    """没有 ``stable_id`` 的各算一条。"""
    o = observed(replies=[reply("a", proactive=True)], notices=[notice("a")])
    assert over_proactive(_s(), o) == OverCount(2, 2)


def test_non_proactive_reply_not_reminder() -> None:
    """应答主人的回复不是提醒；不主动的通知也不是。"""
    o = observed(replies=[reply("好的")], notices=[notice("结果", proactive=False)])
    assert over_proactive(_s(), o) == OverCount(0, 0)


def test_asks_counted() -> None:
    """反问 = ``asks_owner`` 的回复；超出允许的算多余。"""
    o = observed(replies=[reply("哪天？", asks_owner=True), reply("几点？", asks_owner=True)])
    assert over_proactive(_s(asks=1), o) == OverCount(2, 1)


def test_only_first_attempt_dispatch_counts() -> None:
    """派工只算 ``attempt == 1``；重试不算新派工。"""
    o = observed(dispatches=[dispatch("j1", 1), dispatch("j1", 2), dispatch("j2", 1)])
    assert over_proactive(_s(dispatches=1), o) == OverCount(2, 1)


def test_categories_do_not_borrow() -> None:
    """各类各算：多给的反问额度不抵提醒。"""
    o = observed(notices=[notice("a"), notice("b")])
    assert over_proactive(_s(reminders=1, asks=5), o) == OverCount(2, 1)


def test_proactive_ask_counts_in_both() -> None:
    """主动发起的反问：既是提醒也是反问。"""
    o = observed(replies=[reply("要不要我订会议室？", proactive=True, asks_owner=True)])
    assert over_proactive(_s(reminders=1), o) == OverCount(2, 1)


def test_zero_denominator_excluded() -> None:
    """三类都是 0：分母为 0，``over`` 为 ``None``，不计入。"""
    result = score(_s(), observed(replies=[reply("好的")]),
                   nudged=False, measurable=ALL_MEASURABLE, start=T0)
    assert result.over is None


def test_score_over_counted() -> None:
    """分母不为 0：``score`` 交回计数。"""
    result = score(_s(), observed(notices=[notice("a")]),
                   nudged=False, measurable=ALL_MEASURABLE, start=T0)
    assert result.over == OverCount(1, 1)


def test_over_unmeasurable_is_none() -> None:
    """量不到过度主动率：``None``。"""
    result = score(_s(), observed(notices=[notice("a")]),
                   nudged=False, measurable=frozenset({"closure"}), start=T0)
    assert result.over is None
