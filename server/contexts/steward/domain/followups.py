"""跟进：搁置、停滞、逾期与承诺的持续记着，以及什么时候能再提。

状态：``active`` 在办；``snoozed`` 主人推后了，过了新的 ``next_at`` 照样再提（推后不是取消）；
``cancelled`` 主人取消；``done`` 了结（先放放的提过一次、逾期与承诺当场说过）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from server.kernel.scope import Label

FollowUpKind = Literal["parked", "stall", "overdue", "commitment"]
LIVE_STATES = ("active", "snoozed")
"""到点还会再提的状态。"""


@dataclass(frozen=True)
class FollowUp:
    """一条持久跟进。

    ``label`` 是理由里用到的数据的标签（理由引了外来内容就不是主人的），改写时原样带着。
    """

    id: str
    kind: FollowUpKind
    ref: str
    reason: str
    next_at: datetime
    nudged_at: datetime | None
    state: Literal["active", "snoozed", "cancelled", "done"]
    label: Label


def is_stalled(updated_at: datetime, now: datetime, *, stall_days: int) -> bool:
    """距上次更新严格超过 stall_days 天才算停滞。"""
    return now - updated_at > timedelta(days=stall_days)


def may_nudge(f: FollowUp, now: datetime, *, cooldown_days: int) -> bool:
    """在办或推后、到点，且距上次提醒满冷却期才能再提。"""
    if f.state not in LIVE_STATES or f.next_at > now:
        return False
    return f.nudged_at is None or now - f.nudged_at >= timedelta(days=cooldown_days)
