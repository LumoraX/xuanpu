"""改进信号：按主人、按当地日子数类型；不认识的类型不计。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest

from evals.signals import SIGNAL_TYPES, count_signals
from server.kernel.scope import Actor


@dataclass(frozen=True)
class _Event:
    """只有四个字段的事件。"""

    owner_id: str
    type: str
    at: datetime
    actor: Actor = Actor("butler", "butler")


def test_counts_by_owner_and_day() -> None:
    """同一主人同一当地日子的同类信号累加；上海时间跨日分开数。"""
    events = [
        _Event("own_a", "steward.ConcernDismissed", datetime(2026, 12, 2, 1, tzinfo=UTC)),
        _Event("own_a", "steward.ConcernDismissed", datetime(2026, 12, 2, 2, tzinfo=UTC)),
        _Event("own_a", "workshop.JobFailed", datetime(2026, 12, 2, 17, tzinfo=UTC)),
        _Event("own_b", "governance.UndoPerformed", datetime(2026, 12, 2, 1, tzinfo=UTC)),
    ]
    counts = count_signals(events, timezone="Asia/Shanghai")
    assert counts[("own_a", date(2026, 12, 2))] == {"concern_dismissed": 2}
    assert counts[("own_a", date(2026, 12, 3))] == {"job_failed": 1}
    assert counts[("own_b", date(2026, 12, 2))] == {"undo": 1}


def test_unknown_types_ignored() -> None:
    """不在信号表里的事件类型不计。"""
    events = [_Event("own_a", "agenda.TodoCreated", datetime(2026, 12, 2, tzinfo=UTC))]
    assert count_signals(events, timezone="Asia/Shanghai") == {}


def test_naive_time_rejected() -> None:
    """不带时区的时间不悄悄当成 UTC。"""
    events = [_Event("own_a", "steward.FollowUpNudged", datetime(2026, 12, 2))]  # noqa: DTZ001
    with pytest.raises(ValueError, match="时区"):
        count_signals(events, timezone="Asia/Shanghai")


def test_signal_table_covers_first_version() -> None:
    """第一版的五种信号都在表里。"""
    assert set(SIGNAL_TYPES.values()) == {
        "concern_dismissed", "undo", "follow_up", "job_failed", "gate_denied"}
