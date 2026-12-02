"""时间规则：主人当地的一天、同步重试的退避、提醒补发与下一次、承诺的到点时刻。"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from server.contexts.agenda.domain.records import check_timezone, require_aware
from server.contexts.agenda.reminders.schedule import latest_due, next_due

if TYPE_CHECKING:
    from datetime import date

SYNC_BACKOFF = (60, 300, 1800, 7200, 21600)
"""正本写不进去后的重试间隔（秒）：1 分钟、5 分钟、30 分钟、2 小时、6 小时。"""

DAILY_RETRY_SECONDS = 86400
"""退避表用完之后每天重试一次。"""

PROMISE_LEAD = timedelta(hours=24)
"""主人答应别人的承诺，到期前多久先提一次。"""

Repeat = Literal["once", "daily", "weekly"]
"""提醒的重复方式。"""

Direction = Literal["owner_promised", "promised_to_owner"]
"""承诺的方向：主人答应别人的，或别人答应主人的。"""

Phase = Literal["before", "due"]
"""承诺到点的阶段：到期前 24 小时，或到期时。"""


def local_day(now: datetime, timezone: str) -> tuple[date, datetime, datetime]:
    """``now`` 在主人时区里是哪一天，以及这一天的区间 [当地 0 点, 次日当地 0 点)。

    Raises:
        AgendaRuleError: ``now`` 没带时区，或时区名无效。
    """
    require_aware(now)
    zone = ZoneInfo(check_timezone(timezone))
    day = now.astimezone(zone).date()
    start = datetime.combine(day, time(0), tzinfo=zone)
    end = datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone)
    return day, start, end


def retry_delay(attempts: int) -> timedelta:
    """第 ``attempts`` 次写失败后等多久再试（从 1 数起）。

    Raises:
        ValueError: ``attempts`` 小于 1。
    """
    if attempts < 1:
        raise ValueError(f"失败次数从 1 数起：{attempts}")
    if attempts <= len(SYNC_BACKOFF):
        return timedelta(seconds=SYNC_BACKOFF[attempts - 1])
    return timedelta(seconds=DAILY_RETRY_SECONDS)


def _from_stamp(stamp: float) -> datetime:
    """时间戳转成 UTC 的带时区时间。"""
    return datetime.fromtimestamp(stamp, UTC)


def reminder_after_fire(due_at: datetime, timezone: str, repeat: Repeat,
                        fired_at: datetime) -> tuple[datetime, datetime | None]:
    """提醒到点时：这次补的是哪一刻，下一次排在哪一刻（一次性的为 None）。

    错过好几次的重复提醒只补最近的一次（``latest_due``），下一次是严格晚于 ``fired_at`` 的
    当地同一钟点（``next_due``，跨夏令时保持墙上时钟）。返回值都是 UTC。

    Raises:
        AgendaRuleError: 时间没带时区，或时区名无效。
    """
    require_aware(due_at, fired_at)
    zone_name = check_timezone(timezone)
    due, now = due_at.timestamp(), fired_at.timestamp()
    this = _from_stamp(latest_due(due, zone_name, repeat, now))
    upcoming = next_due(due, zone_name, repeat, now)
    return this, None if upcoming is None else _from_stamp(upcoming)


def commitment_marks(direction: Direction, due_at: datetime,
                     now: datetime) -> list[tuple[Phase, datetime]]:
    """一条承诺要排的到点时刻。

    主人答应别人的：到期前 24 小时（晚于 ``now`` 才排）与到期时各一次；别人答应主人的：只在到期
    时一次。到期时刻已过的排在 ``now``，到点即补。

    Raises:
        AgendaRuleError: 时间没带时区。
    """
    require_aware(due_at, now)
    marks: list[tuple[Phase, datetime]] = []
    if direction == "owner_promised" and due_at - PROMISE_LEAD > now:
        marks.append(("before", due_at - PROMISE_LEAD))
    marks.append(("due", max(due_at, now)))
    return marks


__all__ = [
    "DAILY_RETRY_SECONDS",
    "PROMISE_LEAD",
    "SYNC_BACKOFF",
    "Direction",
    "Phase",
    "Repeat",
    "commitment_marks",
    "local_day",
    "reminder_after_fire",
    "retry_delay",
]
