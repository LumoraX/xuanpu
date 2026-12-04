"""能不能等、等到几点、几点再提醒（设计稿第 5.2 节）：纯函数，时间一律由调用方传入。

「能等」的条件只调 ``policy.needs_silence``（开工前评审 R12），不另写一份；``MONEY``、``APPROVAL``、
染外来、外来引出、回应外来条目、管家没说打算的，都由它挡住。算出的时刻再过两道：离现在太近不等；
发起与到点落在同一段静默时段里不等（主人收不到任何提醒就到点了）。到点前的提醒落在静默时段里，
挪到这段静默开始前 15 分钟；挪完离现在不到 30 分钟就不提醒。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING

from server.kernel.gate.policy import needs_silence
from server.kernel.gate.ports import SilencePlan

if TYPE_CHECKING:
    from datetime import tzinfo

    from server.contexts.governance.silence.domain.settings import SilenceSettings
    from server.kernel.gate.ports import GateRequest

QUIET_LEAD = timedelta(minutes=15)
"""提醒落在静默时段里时，挪到静默开始前多久。"""


@dataclass(frozen=True)
class SilenceLimits:
    """久不回的几条线（来自配置段 ``v2.silence``）。

    Attributes:
        deadline_margin: 离期限至少留多久。
        remind_before: 到点前多久提醒。
        min_wait: 能等的时间短于它就不等，也是提醒离现在的最短间隔。
    """

    deadline_margin: timedelta = timedelta(hours=2)
    remind_before: timedelta = timedelta(hours=2)
    min_wait: timedelta = timedelta(minutes=30)


@dataclass(frozen=True)
class QuietHours:
    """主人的静默时段（本地时刻）与时区；开始等于结束表示没有静默时段。"""

    tz: tzinfo
    start: time
    end: time


def quiet_span(at: datetime, quiet: QuietHours) -> tuple[datetime, datetime] | None:
    """``at`` 落在哪一段静默时段里（起、止，UTC，止不含）；不在任何一段里为 None。"""
    if quiet.start == quiet.end:
        return None
    local = at.astimezone(quiet.tz)
    crosses = quiet.start > quiet.end
    for offset in (-1, 0):
        day = local.date() + timedelta(days=offset)
        begin = datetime.combine(day, quiet.start, tzinfo=quiet.tz)
        end_day = day + timedelta(days=1) if crosses else day
        finish = datetime.combine(end_day, quiet.end, tzinfo=quiet.tz)
        if begin <= local < finish:
            return begin.astimezone(UTC), finish.astimezone(UTC)
    return None


def _minute(at: datetime) -> datetime:
    """截到整分钟（秒舍去）。"""
    return at.replace(second=0, microsecond=0)


def remind_for(wait_until: datetime, *, now: datetime, limits: SilenceLimits,
               quiet: QuietHours) -> datetime | None:
    """到点前提醒的时刻：``wait_until − remind_before``，落在静默里挪到静默开始前 15 分钟；太近为 None。"""
    remind = wait_until - limits.remind_before
    span = quiet_span(remind, quiet)
    if span is not None:
        remind = span[0] - QUIET_LEAD
    if remind < now + limits.min_wait:
        return None
    return remind


def plan_wait(request: GateRequest, *, now: datetime, settings: SilenceSettings,
              limits: SilenceLimits, quiet: QuietHours) -> SilencePlan | None:
    """能等就交回等到几点、几点提醒；不能等（一直等主人定）交回 None。"""
    if not settings.enabled:
        return None
    if not needs_silence(request, pending_unknown=False, grant=None):
        return None
    wait_until = now + timedelta(hours=settings.hours)
    deadline = request.facts.deadline if request.facts is not None else None
    if deadline is not None:
        wait_until = min(wait_until, deadline - limits.deadline_margin)
    wait_until = _minute(wait_until)
    if wait_until - now < limits.min_wait:
        return None
    span = quiet_span(now, quiet)
    if span is not None and span == quiet_span(wait_until, quiet):
        return None  # 发起与到点在同一段静默里：主人收不到任何提醒就到点了
    return SilencePlan(wait_until=wait_until,
                       remind_at=remind_for(wait_until, now=now, limits=limits, quiet=quiet))


__all__ = ["QUIET_LEAD", "QuietHours", "SilenceLimits", "plan_wait", "quiet_span", "remind_for"]
