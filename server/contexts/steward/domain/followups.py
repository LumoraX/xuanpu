"""跟进：搁置、停滞、逾期与承诺的持续记着，以及什么时候能再提。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

FollowUpKind = Literal["parked", "stall", "overdue", "commitment"]


@dataclass(frozen=True)
class FollowUp:
    """一条持久跟进。"""

    id: str
    kind: FollowUpKind
    ref: str
    reason: str
    next_at: datetime
    nudged_at: datetime | None
    state: Literal["active", "snoozed", "cancelled", "done"]


def is_stalled(updated_at: datetime, now: datetime, *, stall_days: int) -> bool:
    """距上次更新严格超过 stall_days 天才算停滞。"""
    return now - updated_at > timedelta(days=stall_days)


def may_nudge(f: FollowUp, now: datetime, *, cooldown_days: int) -> bool:
    """在办、到点，且距上次提醒满冷却期才能再提。"""
    if f.state != "active" or f.next_at > now:
        return False
    return f.nudged_at is None or now - f.nudged_at >= timedelta(days=cooldown_days)
