"""主人当地时间：当地此刻与下一个当地时刻。

静默时段、当地日、晨报时刻都按主人时区的墙上时钟算；夏令时切换那天，「08:00」仍是当地
墙上的 08:00（换算成 UTC 时差会变）。内核不 import 上下文，所以不复用
``agenda/reminders/schedule.py``，按同样的写法另写一份。
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

_LOOKAHEAD_DAYS = 3
"""往后找当地时刻的天数；跨夏令时也一定在这几天里找到。"""


def _require_aware(now: datetime) -> None:
    """要求 ``now`` 带时区；不带就报错，不猜它是哪里的时间。"""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now 必须带时区")


def local_now(now: datetime, timezone: str) -> datetime:
    """把 ``now`` 换成主人时区的当地时间（``tzinfo`` 是 ``ZoneInfo``）。

    时区名不认识时 ``ZoneInfo`` 抛 ``ZoneInfoNotFoundError``，原样上抛。
    """
    _require_aware(now)
    return now.astimezone(ZoneInfo(timezone))


def next_local(now: datetime, timezone: str, at: time) -> datetime:
    """严格晚于 ``now`` 的第一个当地 ``at``，换成 UTC 返回。

    按墙上时钟逐日试：当天的 ``at`` 已过（或正好是此刻）就取下一天。当地不存在的时刻
    （夏令时跳过的那一小时）按 ``fold=0`` 的偏移换算，落在跳过之后；重复的时刻取第一次。
    """
    zone = ZoneInfo(timezone)
    local = local_now(now, timezone)
    wall = at.replace(tzinfo=None)
    for offset in range(_LOOKAHEAD_DAYS):
        day = local.date() + timedelta(days=offset)
        candidate = datetime.combine(day, wall, tzinfo=zone).astimezone(UTC)
        if candidate > now:
            return candidate
    raise AssertionError(f"{_LOOKAHEAD_DAYS} 天内找不到当地 {at}：时区数据异常")
