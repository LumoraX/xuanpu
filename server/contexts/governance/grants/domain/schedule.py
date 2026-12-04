"""定期授权的下一次触发时刻（主人时区；设计稿第 5.6 节）。

- ``weekly``：下一个「周 day 的 at」；
- ``monthly``：下一个「day 日的 at」（day 至多 28，每个月都有）；
- ``once``：``on`` 那天的 at，已过就没有下一次。

都严格晚于 ``after``；超过授权到期的交回 ``None``（不再排）。``run_key`` 按主人本地日期去重。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, tzinfo
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.contexts.governance.api import GrantSchedule


def _at(day: date, hhmm: str, tz: tzinfo) -> datetime:
    """某个本地日期的某个本地时刻（带时区）。"""
    return datetime.combine(day, time.fromisoformat(hhmm), tzinfo=tz)


def _next_month(day: date) -> date:
    """下个月的 1 日。"""
    return date(day.year + (day.month == 12), day.month % 12 + 1, 1)


def next_run(schedule: GrantSchedule, *, after: datetime, until: datetime,
             tz: tzinfo) -> datetime | None:
    """``after`` 之后的下一次触发时刻；到期前没有了交回 ``None``。"""
    local = after.astimezone(tz).date()
    found: datetime | None
    if schedule.kind == "once":
        if schedule.on is None:
            raise ValueError("一次性的时间表没有日期（构造时本该拒）")
        found = _at(schedule.on, schedule.at, tz)
        found = found if found > after else None
    elif schedule.kind == "weekly":
        ahead = (schedule.day - local.isoweekday()) % 7
        found = _at(local + timedelta(days=ahead), schedule.at, tz)
        if found <= after:
            found += timedelta(days=7)
    else:
        found = _at(local.replace(day=schedule.day), schedule.at, tz)
        if found <= after:
            found = _at(_next_month(local).replace(day=schedule.day), schedule.at, tz)
    if found is None or found >= until:
        return None
    return found


def run_key(grant_id: str, at: datetime, tz: tzinfo) -> str:
    """一次到点的去重键：``grant:<grant_id>:<主人本地日期>``（裁定 N2-4）。"""
    return f"grant:{grant_id}:{at.astimezone(tz).date().isoformat()}"


__all__ = ["next_run", "run_key"]
