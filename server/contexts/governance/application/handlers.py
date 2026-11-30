"""治理的事件处理器：「忘掉」的痕迹，与每天一次的过期清理。

- ``ForgottenTrail``：记忆上下文删了东西（``memory.AssertionForgotten``），治理只记一行
  「删过一条」，**不读也不写**载荷里除 ``kind`` 之外的任何字段（被忘掉的内容不能在留痕里复活）；
- ``Sweeper``：每位主人每天当地凌晨排一个定时，到点删过期的撤回句柄（快照随之消失）与 30 天前
  已了结的判定；留痕行与事件日志不删。
"""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.adapters.documents import (
    DECISIONS,
    GovernanceDocuments,
    label_for,
)
from server.contexts.governance.domain.models import RecordItem, UndoEntry
from server.kernel.scope import OwnerInactive

if TYPE_CHECKING:
    from server.contexts.governance.application import Clock, Provider
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

__all__ = ["FORGOTTEN_TYPE", "SWEEP_KEY", "SWEEP_TOPIC", "ForgottenTrail", "Sweeper",
           "next_sweep_at"]

logger = logging.getLogger(__name__)

FORGOTTEN_TYPE = "memory.AssertionForgotten"
"""记忆上下文删东西时投的事件（由记忆那条线登记；这里只按名字订阅）。"""

SWEEP_TOPIC = "governance.sweep"
SWEEP_KEY = "governance:sweep"

_DECISION_KEEP = timedelta(days=30)
"""已了结的判定留 30 天。"""


class ForgottenTrail:
    """按「忘掉了」事件留一行痕迹，并投 ``governance.Forgotten``；同一事件只处理一次。"""

    def __init__(self, *, storage: Provider[Storage], issuer: Provider[ScopeIssuer]) -> None:
        """注入存储与作用域签发器。"""
        self._storage = storage
        self._issuer = issuer
        self._docs = GovernanceDocuments()

    async def __call__(self, envelope: EventEnvelope) -> None:
        """处理一条 ``memory.AssertionForgotten``；载荷缺 ``kind`` 就抛 ``KeyError``。

        主人不是 active 时签发作用域抛 ``OwnerInactive``，不吞掉：事件留着，主人恢复后会重投。
        """
        kind = envelope.payload["kind"]
        scope = await self._issuer().system(envelope.owner_id, actor_id="governance.forgotten")
        record_id = f"rec_forgot_{envelope.event_id}"
        if await self._docs.record(self._storage().documents, scope, record_id) is not None:
            return
        summary = "删过一个记忆里的人或事" if kind == "entity" else "删过一条记忆"
        async with self._storage().unit_of_work(scope) as uow:
            await self._docs.append_record(uow, scope, RecordItem(
                id=record_id, at=envelope.at, actor=envelope.actor, kind="forgotten",
                action="memory.forget", summary=summary, ref=envelope.event_id))
            uow.events.append(
                "governance.Forgotten",
                {"context": "memory", "kind": kind, "cause_event_id": envelope.event_id},
                label=label_for(scope), causation_id=envelope.event_id)


def next_sweep_at(now: datetime, timezone: str, hour: int) -> datetime:
    """主人当地时区里严格晚于 ``now`` 的下一个 ``hour:00``（带时区）。"""
    tz = ZoneInfo(timezone)
    local = now.astimezone(tz)
    day = local.date()
    candidate = datetime.combine(day, time(hour), tzinfo=tz)
    if candidate <= local:
        candidate = datetime.combine(day + timedelta(days=1), time(hour), tzinfo=tz)
    return candidate


_RUNNING_STALE = timedelta(days=1)
"""``running`` 超过这么久还没结局，就当是进程崩溃遗留。"""


def _stale_running(entry: UndoEntry, now: datetime) -> bool:
    """过期的 ``running`` 句柄是否已是崩溃遗留（``started_at`` 在 1 天前；缺开始时间也算）。"""
    return entry.started_at is None or now - entry.started_at > _RUNNING_STALE


class Sweeper:
    """每日清理：排定时、到点清过期的撤回快照与旧判定。"""

    def __init__(self, *, storage: Provider[Storage], issuer: Provider[ScopeIssuer],
                 scheduler: Provider[Scheduler], profiles: Provider[OwnerProfiles],
                 clock: Clock, hour: int = 3) -> None:
        """注入存储、签发器、定时器、主人资料、时钟与每天清理的钟点（主人当地）。"""
        self._storage = storage
        self._issuer = issuer
        self._scheduler = scheduler
        self._profiles = profiles
        self._clock = clock
        self._hour = hour
        self._docs = GovernanceDocuments()
        self._ensured: set[str] = set()

    async def ensure(self, scope: Scope) -> None:
        """保证这位主人有一个待触发的清理定时；本进程确认过就不再问。"""
        owner = str(scope.owner_id)
        if owner in self._ensured:
            return
        if not await self._scheduler().pending(scope, topic=SWEEP_TOPIC):
            await self._schedule_next(scope)
        self._ensured.add(owner)

    async def _schedule_next(self, scope: Scope) -> None:
        """按主人的时区排下一次清理。"""
        profile = await self._profiles().profile(scope)
        at = next_sweep_at(self._clock(), profile.timezone, self._hour)
        await self._scheduler().schedule(scope, key=SWEEP_KEY, at=at, topic=SWEEP_TOPIC,
                                         payload={})

    async def on_decided(self, envelope: EventEnvelope) -> None:
        """有了判定或撤回登记，就保证这位主人有清理定时；主人不是 active 就跳过并记警告。"""
        try:
            scope = await self._issuer().system(envelope.owner_id, actor_id="governance.sweep")
        except OwnerInactive:
            logger.warning("主人 %s 不是 active，跳过排清理定时", envelope.owner_id)
            return
        await self.ensure(scope)

    async def on_timer(self, envelope: EventEnvelope) -> None:
        """清理定时到点：清一遍，再排下一次（清失败也要排，免得从此不清）。

        主人不是 active 时签发抛 ``OwnerInactive``，不吞掉：定时事件留着，主人恢复后会重投。
        """
        if envelope.payload["topic"] != SWEEP_TOPIC:
            return
        scope = await self._issuer().system(envelope.owner_id, actor_id="governance.sweep")
        try:
            await self.sweep(scope)
        finally:
            await self._schedule_next(scope)

    async def sweep(self, scope: Scope) -> tuple[int, int]:
        """删过期的撤回句柄与 30 天前已了结的判定；返回（撤回数，判定数）。

        留痕行与事件不删。刚开始撤的 ``running`` 句柄先留着，下次再清；``running`` 超过 1 天
        （真在撤的最多 ``undo_timeout_seconds``，只能是进程崩溃遗留）照删；与别的写者争用版本时抛
        ``VersionConflict``，由调用方决定重试。
        """
        now = self._clock()
        storage = self._storage()
        store = storage.documents
        undos = [(e, v) for e, v in await self._docs.expired_undos(store, scope, now)
                 if e.status != "running" or _stale_running(e, now)]
        decisions = [(d, v) for d, v in
                     await self._docs.old_decisions(store, scope, now - _DECISION_KEEP)
                     if d.is_settled]
        async with storage.unit_of_work(scope) as uow:
            for entry, version in undos:
                await self._docs.delete_undo(uow, scope, entry.id, version=version)
            for decision, version in decisions:
                await uow.documents.delete(scope, DECISIONS, decision.id,
                                           expected_version=version)
        return len(undos), len(decisions)

    async def ensure_all(self) -> None:
        """启动时给所有主人补排清理定时；停用的主人跳过并记一条警告。"""
        skipped: list[str] = []
        async for owner in self._storage().owners():
            try:
                scope = await self._issuer().system(owner, actor_id="governance.sweep")
            except OwnerInactive:
                skipped.append(owner)
                continue
            await self.ensure(scope)
        if skipped:
            logger.warning("清理定时跳过了不是 active 的主人：%s", "、".join(skipped))

