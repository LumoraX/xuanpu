"""长期授权的定时（设计稿第 5.6 节）：排定、取消与四个 ``workflow.TimerFired`` 主题的处理。

键按授权分：``grants.expire:<id>``（到期）、``grants.expiry_notice:<id>``（到期前提醒）、
``grants.schedule:<id>``（定期到点）、``grants.proposal_expire:<id>``（提议作废）。确认、延期时重排
（同键再调即改期）；收回、作废时全部取消。处理器先重读文档，状态或时刻对不上就什么都不做——定时
至少投一次、可能晚到；改状态一律带版本写，冲突时重读再判。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.governance.grants.adapters.documents import MAX_RUNS, iso, load, save
from server.contexts.governance.grants.domain.schedule import next_run, run_key
from server.kernel.notify.ports import Notification
from server.kernel.storage.ports import VersionConflict
from server.kernel.workflow.events import TimerFired

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import tzinfo

    from server.contexts.governance.grants.adapters.documents import GrantRecord
    from server.contexts.governance.grants.domain.model import GrantLimits
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

logger = logging.getLogger(__name__)

EXPIRE = "grants.expire"
NOTICE = "grants.expiry_notice"
SCHEDULE = "grants.schedule"
PROPOSAL = "grants.proposal_expire"
TOPICS = (EXPIRE, NOTICE, SCHEDULE, PROPOSAL)
"""本线的四个定时主题。"""
HANDLER = "governance.grants"
"""处理器名，也是系统执行者的 id。"""
_RETRIES = 5


def timer_key(topic: str, grant_id: str) -> str:
    """一条授权某个主题的定时键。"""
    return f"{topic}:{grant_id}"


class GrantTimers:
    """排定与取消一条授权的定时。"""

    def __init__(self, scheduler: Callable[[], Scheduler], limits: GrantLimits) -> None:
        """注入定时端口与上限（提醒提前几天、提议几天作废）。"""
        self._scheduler = scheduler
        self._limits = limits

    @property
    def limits(self) -> GrantLimits:
        """上限（处理器判提醒的约定时刻用）。"""
        return self._limits

    async def _put(self, scope: Scope, topic: str, grant_id: str, at: datetime) -> None:
        """排一个定时；载荷带授权号与约定时刻（处理时据此判陈旧）。"""
        await self._scheduler().schedule(scope, key=timer_key(topic, grant_id), at=at,
                                         topic=topic, payload={"grant_id": grant_id,
                                                               "at": iso(at)})

    async def arm_proposal(self, scope: Scope, rec: GrantRecord) -> None:
        """提议：到点（提出后 ``proposal_days`` 天）还没确认就作废。"""
        at = rec.grant.created_at + timedelta(days=self._limits.proposal_days)
        await self._put(scope, PROPOSAL, rec.grant.id, at)

    async def arm_active(self, scope: Scope, rec: GrantRecord, *, now: datetime,
                         tz: tzinfo) -> None:
        """生效（确认、延期、手动建）：排到期、到期前提醒、下一次定期到点；作废定时取消。"""
        grant = rec.grant
        until = grant.scope.until
        await self._scheduler().cancel(scope, key=timer_key(PROPOSAL, grant.id))
        await self._put(scope, EXPIRE, grant.id, until)
        notice_at = until - timedelta(days=self._limits.expiry_notice_days)
        long_enough = until - now >= timedelta(days=self._limits.notice_min_days)
        if long_enough and notice_at > now:
            await self._put(scope, NOTICE, grant.id, notice_at)
        else:
            await self._scheduler().cancel(scope, key=timer_key(NOTICE, grant.id))
        await self.arm_schedule(scope, rec, after=now, tz=tz)

    async def arm_schedule(self, scope: Scope, rec: GrantRecord, *, after: datetime,
                           tz: tzinfo) -> datetime | None:
        """排下一次定期到点；没有下一次就取消，交回排的时刻。"""
        schedule = rec.grant.scope.schedule
        at = None if schedule is None else next_run(schedule, after=after,
                                                    until=rec.grant.scope.until, tz=tz)
        if at is None:
            await self._scheduler().cancel(scope, key=timer_key(SCHEDULE, rec.grant.id))
        else:
            await self._put(scope, SCHEDULE, rec.grant.id, at)
        return at

    async def disarm(self, scope: Scope, grant_id: str) -> None:
        """收回、作废：四个定时全部取消。"""
        for topic in TOPICS:
            await self._scheduler().cancel(scope, key=timer_key(topic, grant_id))


class GrantTimerHandler:
    """处理 ``workflow.TimerFired`` 里本线的四个主题；别的主题不理。"""

    def __init__(self, *, storage: Callable[[], Storage], issuer: Callable[[], ScopeIssuer],
                 timers: GrantTimers, notifier: Callable[[], Notifier],
                 profiles: Callable[[], OwnerProfiles], clock: Callable[[], datetime]) -> None:
        """注入存储、系统作用域签发、定时、通知、主人资料与时钟。"""
        self._storage = storage
        self._issuer = issuer
        self._timers = timers
        self._notifier = notifier
        self._profiles = profiles
        self._clock = clock

    async def __call__(self, envelope: EventEnvelope) -> None:
        """按主题分派；陈旧的（状态或时刻对不上）什么都不做。"""
        fired = TimerFired.model_validate(envelope.payload)
        if fired.topic not in TOPICS:
            return
        scope = await self._issuer().system(envelope.owner_id, actor_id=HANDLER)
        grant_id = str(fired.payload["grant_id"])
        at = datetime.fromisoformat(str(fired.payload["at"]))
        for _ in range(_RETRIES):
            try:
                await self._dispatch(scope, fired.topic, grant_id, at)
            except VersionConflict:
                continue
            return
        raise VersionConflict(f"授权 {grant_id} 争用过多，{fired.topic} 留待重送")

    async def _dispatch(self, scope: Scope, topic: str, grant_id: str, at: datetime) -> None:
        """读文档，按主题办一次。"""
        rec = await load(self._storage().documents, scope, grant_id)
        if rec is None:
            logger.debug("授权定时到点时授权已不存在：%s", grant_id)
            return
        if topic == EXPIRE:
            await self._expire(scope, rec, "active")
        elif topic == PROPOSAL:
            await self._expire(scope, rec, "proposed")
        elif topic == NOTICE:
            await self._notice(scope, rec, at)
        else:
            await self._scheduled(scope, rec, at)

    async def _expire(self, scope: Scope, rec: GrantRecord, state: str) -> None:
        """到期（或提议作废）：仍是 ``state`` 且到了点 → ``expired``、``GrantExpired``。"""
        now = self._clock()
        grant = rec.grant
        if grant.state != state:
            return
        due = grant.scope.until if state == "active" else None
        if due is not None and now < due:
            return  # 延过期：这个定时陈旧了，新的已排好
        expired = replace(rec, grant=replace(grant, state="expired"), expired_at=now)
        async with self._storage().unit_of_work(scope) as uow:
            await save(uow.documents, scope, expired)
            uow.events.append("governance.GrantExpired", {"grant_id": grant.id},
                              label=grant.label)
        await self._timers.disarm(scope, grant.id)

    async def _notice(self, scope: Scope, rec: GrantRecord, at: datetime) -> None:
        """到期前提醒：仍生效、到期没变过（约定时刻对得上）才发一条主动的 ``concern``。"""
        grant = rec.grant
        expected = grant.scope.until - timedelta(days=self._timers.limits.expiry_notice_days)
        if grant.state != "active" or at != expected or self._clock() >= grant.scope.until:
            return
        tz = ZoneInfo((await self._profiles().profile(scope)).timezone)
        day = grant.scope.until.astimezone(tz).date().isoformat()
        await self._notifier().notify(scope, Notification(
            kind="concern", urgency="digest", title="长期授权快到期了",
            body=f"「{grant.summary}」{day}到期；要续在「更多 · 长期授权」点延期",
            ref=grant.id, proactive=True))

    async def _scheduled(self, scope: Scope, rec: GrantRecord, at: datetime) -> None:
        """定期到点：仍生效、本地这一天没跑过 → 同一事务记 ``runs`` 并发 ``GrantScheduleDue``。"""
        grant = rec.grant
        now = self._clock()
        if grant.state != "active" or now >= grant.scope.until or grant.scope.schedule is None:
            return
        tz = ZoneInfo((await self._profiles().profile(scope)).timezone)
        key = run_key(grant.id, at, tz)
        if any(r.get("run_key") == key for r in rec.runs):
            # 同一次到点投了两次：不再发事件，但照样排下一次（同键再排是改期，幂等）
            await self._timers.arm_schedule(scope, rec, after=max(at, now), tz=tz)
            return
        runs = (*rec.runs, {"at": iso(at), "run_key": key})[-MAX_RUNS:]
        nxt = next_run(grant.scope.schedule, after=max(at, now), until=grant.scope.until, tz=tz)
        updated = replace(rec, runs=runs, next_run_at=nxt)
        async with self._storage().unit_of_work(scope) as uow:
            await save(uow.documents, scope, updated)
            uow.events.append("governance.GrantScheduleDue",
                              {"grant_id": grant.id, "run_key": key}, label=grant.label)
        await self._timers.arm_schedule(scope, updated, after=max(at, now), tz=tz)


__all__ = ["EXPIRE", "HANDLER", "NOTICE", "PROPOSAL", "SCHEDULE", "TOPICS", "GrantTimerHandler",
           "GrantTimers", "timer_key"]
