"""盯守的事件处理器（设计稿第 5.3、5.7 节）：建、关、记改稿，把定时分给提醒与到点，启动对账与清扫。

一个处理器名 ``governance.silence`` 订阅七种事件（共用这位主人的游标与顺序）：

- ``governance.GateDecided``（``verdict == "confirm"``）→ 建盯守：有 ``wait_until`` 的 ``waiting``，同一
  事务发 ``SilenceScheduled``，事务后登记到点与提醒两个定时；没有的 ``open``（一直等）。
- ``governance.DecisionMade``、``governance.DecisionWithdrawn``、``outbound.DraftDiscarded`` → 还在等的关掉、
  取消定时（到点时本线自己收回的那件在 ``judging``，不在这里关）。
- ``outbound.DraftEdited`` → 主人改的记次数（到点发最新一版）；管家改的记一笔（D4，只是防御）。
- ``governance.EffectRecorded`` → 办了的回报；``workflow.TimerFired`` → 本线三个主题。

每一步可重入：建是「新建、已存在就算了」；改都按版本比较交换；结算见 ``settling.py``。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.governance.adapters.documents import GovernanceDocuments
from server.contexts.governance.silence.adapters.documents import (
    iso,
    load_watch,
    query_watches,
    save_watch,
    update_watch,
)
from server.contexts.governance.silence.application.deps import (
    DUE,
    REMIND,
    SWEEP,
    SWEEP_KEY,
    due_key,
    remind_key,
)
from server.contexts.governance.silence.application.planner import quiet_hours
from server.contexts.governance.silence.application.settling import SilenceSettler
from server.contexts.governance.silence.domain import watch as w
from server.contexts.governance.silence.domain.plan import remind_for
from server.contexts.governance.silence.domain.watch import SUMMARY_MAX, SilenceWatch
from server.kernel.scope import OWNER_LABEL, OwnerInactive
from server.kernel.storage.ports import VersionConflict
from server.kernel.workflow.events import TimerFired

if TYPE_CHECKING:
    from server.contexts.governance.domain.models import Decision
    from server.contexts.governance.silence.application.deps import SilenceDeps
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

SUBSCRIBED = ("governance.GateDecided", "governance.DecisionMade",
              "governance.DecisionWithdrawn", "governance.EffectRecorded",
              "outbound.DraftEdited", "outbound.DraftDiscarded", "workflow.TimerFired")
"""本线订阅的事件类型。"""
RETENTION = timedelta(days=30)
"""关了多久的盯守在清扫时删掉（判定、事件与留痕不删）。"""
SWEEP_AT = time(3, 0)


class SilenceWatcher:
    """久不回的事件处理器。"""

    def __init__(self, deps: SilenceDeps) -> None:
        """注入共用依赖。"""
        self._d = deps
        self._docs = GovernanceDocuments()
        self.settler = SilenceSettler(deps)

    async def __call__(self, envelope: EventEnvelope) -> None:
        """按事件类型分派；别的类型、别的定时主题不理。"""
        scope = await self._d.system(envelope.owner_id)
        p = envelope.payload
        kind = envelope.type
        if kind == "governance.GateDecided":
            if p["verdict"] == "confirm":
                await self.on_confirm(scope, str(p["decision_id"]))
        elif kind == "governance.DecisionMade":
            await self.close_live(scope, str(p["decision_id"]), "owner_resolved")
        elif kind == "governance.DecisionWithdrawn":
            await self.close_live(scope, str(p["decision_id"]), "withdrawn")
        elif kind == "governance.EffectRecorded":
            await self.settler.on_effect(scope, str(p["decision_id"]), str(p["outcome"]))
        elif kind == "outbound.DraftEdited":
            await self.on_edited(scope, str(p["draft_id"]), str(p["by"]))
        elif kind == "outbound.DraftDiscarded":
            await self.on_discarded(scope, str(p["draft_id"]))
        elif kind == "workflow.TimerFired":
            await self.on_timer(scope, TimerFired.model_validate(p))

    # ---- 建 ----

    async def on_confirm(self, scope: Scope, decision_id: str) -> None:
        """一件 ``confirm`` 的判定：建盯守（已建过就算了），有期限的登记两个定时。"""
        found = await self._docs.decision(self._d.storage().documents, scope, decision_id)
        if found is None:
            logger.warning("判定 %s 已不在，不建久不回盯守", decision_id)
            return
        decision = found[0]
        watch = await self._new_watch(scope, decision)
        try:
            async with self._d.storage().unit_of_work(scope) as uow:
                await save_watch(uow.documents, scope, watch, version=None)
                if watch.state == "waiting":
                    uow.events.append("governance.SilenceScheduled", {
                        "decision_id": decision_id, "wait_until": iso(watch.wait_until),
                        "remind_at": iso(watch.remind_at), "on_silence": watch.on_silence},
                        label=OWNER_LABEL)
        except VersionConflict:
            # 已建过（重投或另一个实例）：上一次可能建了盯守却没登上定时，照已存的再登一次（幂等）
            existing = await load_watch(self._d.storage().documents, scope, decision_id)
            if existing is not None:
                await self.arm(scope, existing.value)
            return
        await self.arm(scope, watch)

    async def _new_watch(self, scope: Scope, decision: Decision) -> SilenceWatch:
        """由判定文档造一份盯守；提醒时刻与规划用同一个函数、以判定时刻重算（事件晚处理也不变）。"""
        now = self._d.clock()
        waiting = decision.wait_until is not None and decision.on_silence is not None
        remind = None
        if waiting:
            assert decision.wait_until is not None
            quiet = await quiet_hours(scope, self._d.notifier(), self._d.profiles())
            remind = remind_for(decision.wait_until, now=decision.created_at,
                                limits=self._d.limits, quiet=quiet)
        return SilenceWatch(
            decision_id=decision.id, action=decision.action,
            summary=decision.summary[:SUMMARY_MAX], effect=decision.effect,
            on_silence=decision.on_silence, wait_until=decision.wait_until if waiting else None,
            remind_at=remind, deadline=decision.deadline, draft_ref=decision.draft_ref,
            commission_id=decision.commission_id, state="waiting" if waiting else "open",
            created_at=now, updated_at=now)

    async def arm(self, scope: Scope, watch: SilenceWatch) -> None:
        """登记到点、提醒（有就登）与每日清扫的定时；同键再登是改期，幂等。"""
        if watch.state != "waiting" or watch.wait_until is None:
            return
        await self._d.arm(scope, DUE, due_key(watch.decision_id), watch.wait_until,
                          watch.decision_id)
        if watch.remind_at is not None and watch.reminded_at is None:
            await self._d.arm(scope, REMIND, remind_key(watch.decision_id), watch.remind_at,
                              watch.decision_id)
        await self.arm_sweep(scope)

    # ---- 关、记 ----

    async def close_live(self, scope: Scope, decision_id: str, reason: str) -> None:
        """还在等（open、waiting、held）的关掉，取消定时。"""
        now = self._d.clock()
        closed = await update_watch(
            self._d.storage(), scope, decision_id,
            lambda cur: w.close(cur, reason, now) if cur.state in w.LIVE else None)
        if closed is not None:
            await self._d.cancel_timers(scope, decision_id)

    async def _by_draft(self, scope: Scope, draft_id: str) -> list[str]:
        """这份拟稿还在等的盯守。"""
        found = await query_watches(self._d.storage().documents, scope,
                                    where={"draft_ref": draft_id})
        return [v.value.decision_id for v in found if v.value.state in w.LIVE]

    async def on_edited(self, scope: Scope, draft_id: str, by: str) -> None:
        """改稿：主人改的记次数，管家改的记一笔。"""
        now = self._d.clock()

        def mark(cur: SilenceWatch) -> SilenceWatch | None:
            """按改稿人记。"""
            if cur.state not in w.LIVE:
                return None
            if by == "owner":
                return replace(cur, owner_edits=cur.owner_edits + 1, updated_at=now)
            return replace(cur, butler_edited=True, updated_at=now)

        for decision_id in await self._by_draft(scope, draft_id):
            await update_watch(self._d.storage(), scope, decision_id, mark)

    async def on_discarded(self, scope: Scope, draft_id: str) -> None:
        """拟稿丢了：在等的关掉（N1 会另外收回判定，这里只是更早地取消定时）。"""
        for decision_id in await self._by_draft(scope, draft_id):
            await self.close_live(scope, decision_id, "draft_discarded")

    # ---- 定时 ----

    async def on_timer(self, scope: Scope, fired: TimerFired) -> None:
        """本线三个主题。"""
        if fired.topic == SWEEP:
            await self.sweep(scope)
            return
        if fired.topic not in (DUE, REMIND):
            return
        decision_id = str(fired.payload["decision_id"])
        if fired.topic == REMIND:
            await self.settler.remind(scope, decision_id)
        else:
            await self.settler.due(scope, decision_id, fired.late_by_seconds)

    async def arm_sweep(self, scope: Scope) -> None:
        """排下一次每日清扫（主人本地 3 点）。"""
        _, tz = await self._d.locale(scope)
        local = self._d.clock().astimezone(tz)
        at = datetime.combine(local.date(), SWEEP_AT, tzinfo=tz)
        if at <= local:
            at += timedelta(days=1)
        await self._d.scheduler().schedule(scope, key=SWEEP_KEY, at=at, topic=SWEEP,
                                           payload={})

    async def sweep(self, scope: Scope) -> None:
        """删掉关了 30 天以上的盯守，再排下一次。"""
        cutoff = self._d.clock() - RETENTION
        for found in await query_watches(self._d.storage().documents, scope,
                                         where={"state": "closed"}):
            if found.value.updated_at < cutoff:
                async with self._d.storage().unit_of_work(scope) as uow:
                    await uow.documents.delete(scope, "governance.silence_watch",
                                               found.value.decision_id,
                                               expected_version=found.version)
        await self.arm_sweep(scope)

    # ---- 启动对账 ----

    async def reconcile_all(self) -> None:
        """就绪时对每位主人对账一次（主人不是 active 的跳过并记 WARNING）。"""
        skipped: list[str] = []
        async for owner in self._d.storage().owners():
            try:
                scope = await self._d.system(owner)
            except OwnerInactive:
                skipped.append(owner)
                continue
            await self.reconcile(scope)
        if skipped:
            logger.warning("久不回对账跳过了不是 active 的主人：%s", "、".join(skipped))

    async def reconcile(self, scope: Scope) -> None:
        """建盯守与登定时不在一个事务：补登缺的定时；``judging`` 的续上；结算了没回报的补报。"""
        pending = {t.key for t in await self._d.scheduler().pending(scope)}
        watches = await query_watches(self._d.storage().documents, scope,
                                      where={"state": {"$in": ["waiting", "judging",
                                                               "settled"]}})
        for found in watches:
            watch = found.value
            if watch.state == "waiting":
                await self._rearm(scope, watch, pending)
            elif watch.state == "judging":
                await self.settler.resume(scope, watch)
            elif watch.verdict is not None and not watch.verdict.act:
                await self.settler.report_dropped(scope, watch)
            else:
                await self._report_known_outcome(scope, watch)
        if watches and SWEEP_KEY not in pending:
            await self.arm_sweep(scope)

    async def _report_known_outcome(self, scope: Scope, watch: SilenceWatch) -> None:
        """办了却没回报的：判定上已记了结果（结果事件处理前崩了）就按它补报。"""
        found = await self._docs.decision(self._d.storage().documents, scope, watch.decision_id)
        if found is not None and found[0].outcome is not None:
            await self.settler.on_effect(scope, watch.decision_id, found[0].outcome)

    async def _rearm(self, scope: Scope, watch: SilenceWatch, pending: set[str]) -> None:
        """在等的缺定时就补登（错过的点由调度器立即补发）。"""
        assert watch.wait_until is not None
        if due_key(watch.decision_id) not in pending:
            await self._d.arm(scope, DUE, due_key(watch.decision_id), watch.wait_until,
                              watch.decision_id)
        need_remind = (watch.remind_at is not None and watch.reminded_at is None
                       and watch.remind_at > self._d.clock())
        if need_remind and remind_key(watch.decision_id) not in pending:
            assert watch.remind_at is not None
            await self._d.arm(scope, REMIND, remind_key(watch.decision_id), watch.remind_at,
                              watch.decision_id)


def watch_json(watch: SilenceWatch) -> dict[str, Any]:
    """查询 ``silence.watches`` 每项的形状。"""
    return {"decision_id": watch.decision_id, "summary": watch.summary, "action": watch.action,
            "state": watch.state, "on_silence": watch.on_silence,
            "wait_until": iso(watch.wait_until), "remind_at": iso(watch.remind_at),
            "held_reason": watch.held_reason, "created_at": iso(watch.created_at)}


__all__ = ["RETENTION", "SUBSCRIBED", "SilenceWatcher", "watch_json"]
