"""到点前提醒、到点结算与回报（设计稿第 5.4–5.7 节）。

- 提醒：盯守仍在等、没提醒过、还没到点才发；先发通知（``merge=False``）、再同一事务记 ``reminded_at``
  并发 ``SilenceReminded``——崩在中间会多发一条，接受（至多一次重复）。
- 到点：先用比较交换把盯守改成 ``judging`` 并存下结论，再调 ``Gate.settle`` / ``Gate.withdraw``（执行者
  是管家，C28）；重投、并发的另一个实例、重启续上的都拿同一结论。只有把 ``judging`` 改成 ``settled``
  的那一个实例去回报「不办」，所以并发处理同一到点也只回报一次。
- 办了的等 ``governance.EffectRecorded`` 再回报；结果不明不另发（W3-0 已发「等我」）。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.governance.adapters.documents import GovernanceDocuments
from server.contexts.governance.silence.adapters.documents import iso, load_watch, update_watch
from server.contexts.governance.silence.application.deps import BUTLER, DUE, due_key
from server.contexts.governance.silence.domain import watch as w
from server.contexts.governance.silence.domain.due import due_verdict
from server.contexts.governance.silence.domain.texts import (
    REMIND,
    REMIND_EDITED,
    REMIND_TITLE,
    REPORT_DONE,
    REPORT_DONE_TAIL,
    REPORT_DROPPED,
    REPORT_FAILED,
    REPORT_SKIP,
    RESULT_TITLE,
    channel_of,
    when_text,
)
from server.kernel.gate.ports import DecisionNotWaiting, SilenceNotDue
from server.kernel.notify.ports import Notification
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from datetime import datetime

    from server.contexts.governance.silence.application.deps import SilenceDeps
    from server.contexts.governance.silence.domain.due import DueVerdict
    from server.contexts.governance.silence.domain.texts import Lang
    from server.contexts.governance.silence.domain.watch import SilenceWatch
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

_RESOLVED = {"act": "silence_act", "skip": "silence_skip", "withdraw": "withdrawn"}
"""结论 → 闸门上对应的了结方式（重投时闸门已记过同一结论，算成功）。"""
_DROPPED = frozenset({"D1", "D2"})
_GATE_RETRIES = 3


class SilenceSettler:
    """提醒、到点、回报。"""

    def __init__(self, deps: SilenceDeps) -> None:
        """注入共用依赖。"""
        self._d = deps
        self._docs = GovernanceDocuments()

    # ---- 提醒 ----

    async def remind(self, scope: Scope, decision_id: str) -> None:
        """到点前提醒一次（迟到的、已提醒的、不在等的都不发）。"""
        now = self._d.clock()
        found = await load_watch(self._d.storage().documents, scope, decision_id)
        if found is None:
            return
        watch = found.value
        if (watch.state != "waiting" or watch.reminded_at is not None
                or watch.wait_until is None or now >= watch.wait_until):
            return
        lang, tz = await self._d.locale(scope)
        when = when_text(watch.wait_until, tz=tz, now=now, lang=lang)
        intent = "do" if watch.on_silence == "do" else "skip"
        body = REMIND[intent][lang].format(summary=watch.summary, when=when)
        if intent == "do" and watch.owner_edits > 0:
            body += REMIND_EDITED[lang]
        outcome = await self._d.notifier().notify(scope, Notification(
            kind="decision", urgency="interrupt", title=REMIND_TITLE[lang], body=body,
            ref=decision_id, proactive=False, merge=False))

        def mark(cur: SilenceWatch) -> SilenceWatch | None:
            """记下提醒过了（已记的不再记）。"""
            if cur.reminded_at is not None:
                return None
            return replace(cur, reminded_at=now, updated_at=now)

        await update_watch(self._d.storage(), scope, decision_id, mark, event=(
            "governance.SilenceReminded",
            lambda cur: {"decision_id": decision_id, "wait_until": iso(cur.wait_until),
                         "notification_id": outcome.notification_id}))

    # ---- 到点 ----

    async def due(self, scope: Scope, decision_id: str, late_by_seconds: float) -> None:
        """到点：判出结论存成 ``judging``，再结算（``judging`` 的直接用已存结论）。"""
        now = self._d.clock()
        found = await load_watch(self._d.storage().documents, scope, decision_id)
        if found is None or found.value.state not in ("waiting", "judging"):
            return  # held 的继续等主人；settled、closed、open 的什么都不做
        if found.value.state == "waiting" and not await self._still_waiting(scope, decision_id):
            await self._close(scope, decision_id, "not_waiting")
            return
        settings = await self._d.settings(scope)
        lang, tz = await self._d.locale(scope)

        def judge(cur: SilenceWatch) -> SilenceWatch | None:
            """``waiting`` → ``judging``；别人已判过（``judging``）就照他的走。"""
            if cur.state != "waiting" or cur.wait_until is None:
                return None
            verdict = due_verdict(
                now=now, deadline=cur.deadline, on_silence=cur.on_silence,
                butler_edited=cur.butler_edited, late_by_seconds=late_by_seconds,
                hours=settings.hours, lang=lang,
                when=when_text(cur.wait_until, tz=tz, now=now, lang=lang))
            return w.judge(cur, verdict, now)

        await update_watch(self._d.storage(), scope, decision_id, judge)
        current = await load_watch(self._d.storage().documents, scope, decision_id)
        if current is not None and current.value.state == "judging":
            await self.resume(scope, current.value)

    async def _still_waiting(self, scope: Scope, decision_id: str) -> bool:
        """判定还在等主人确认。"""
        found = await self._docs.decision(self._d.storage().documents, scope, decision_id)
        return found is not None and found[0].is_waiting and found[0].waiting == "confirm"

    async def resume(self, scope: Scope, watch: SilenceWatch) -> None:
        """按已存的结论结算（到点、重投、重启续上都走这里）；把它改成 ``settled`` 的去回报不办。"""
        verdict = watch.verdict
        assert verdict is not None  # judging 一定存了结论
        try:
            await self._conclude(scope, watch.decision_id, verdict)
        except DecisionNotWaiting:
            if not await self._settled_as(scope, watch.decision_id, verdict.kind):
                await self._close(scope, watch.decision_id, "owner_resolved")
                return
        except SilenceNotDue as exc:
            if not await self._settled_as(scope, watch.decision_id, verdict.kind):
                await self._not_due(scope, watch, exc)
                return
        now = self._d.clock()
        moved = await update_watch(
            self._d.storage(), scope, watch.decision_id,
            lambda cur: w.settled(cur, now) if cur.state == "judging" else None)
        if moved is not None and not verdict.act:
            await self.report_dropped(scope, moved)

    async def _conclude(self, scope: Scope, decision_id: str, verdict: DueVerdict) -> None:
        """以管家为执行者调 ``settle`` / ``withdraw``；判定文档被并发改了（另一个实例同时结算）就再调
        一次——闸门对同样的结论是空操作，相反的抛 ``DecisionNotWaiting``。"""
        butler = scope.as_actor(BUTLER)
        gate = self._d.gate()
        for attempt in range(_GATE_RETRIES):
            try:
                if verdict.kind == "withdraw":
                    await gate.withdraw(butler, decision_id, reason=verdict.reason)
                else:
                    await gate.settle(butler, decision_id, act=verdict.act,
                                      reason=verdict.reason)
                return
            except VersionConflict:
                if attempt == _GATE_RETRIES - 1:
                    raise

    async def _settled_as(self, scope: Scope, decision_id: str, kind: str) -> bool:
        """闸门上已按同一结论了结（重投、并发的另一个实例或崩溃后续上）：算成功。"""
        found = await self._docs.decision(self._d.storage().documents, scope, decision_id)
        return found is not None and found[0].resolution == _RESOLVED[kind]

    async def _not_due(self, scope: Scope, watch: SilenceWatch, exc: SilenceNotDue) -> None:
        """闸门说不能自己办。还没到点（时钟回拨）：退回 ``waiting``、按原时刻重登到点定时；已过了点
        还被拒（这类事闸门不许久不回自己办）：关掉盯守，这件留在「等我」里一直等主人定。都记一条只含
        判定号与错误码的 WARNING。"""
        now = self._d.clock()
        if watch.wait_until is None or now >= watch.wait_until:
            logger.warning("久不回结算被闸门挡下（%s），不再自己办：%s", exc.code, watch.decision_id)
            await self._close(scope, watch.decision_id, "blocked")
            return
        logger.warning("久不回到点结算被拒（%s），退回等待：%s", exc.code, watch.decision_id)
        back = await update_watch(
            self._d.storage(), scope, watch.decision_id,
            lambda cur: w.back_to_waiting(cur, now) if cur.state == "judging" else None)
        if back is not None and back.wait_until is not None:
            await self._d.arm(scope, DUE, due_key(back.decision_id), back.wait_until,
                              back.decision_id)

    async def _close(self, scope: Scope, decision_id: str, reason: str) -> None:
        """关掉盯守、取消定时。"""
        now = self._d.clock()
        await update_watch(self._d.storage(), scope, decision_id,
                           lambda cur: None if cur.state == "closed" else w.close(cur, reason,
                                                                                  now))
        await self._d.cancel_timers(scope, decision_id)

    # ---- 回报 ----

    async def report_dropped(self, scope: Scope, watch: SilenceWatch) -> None:
        """不办、收回的回报（结算后立即）。"""
        if watch.reported_at is not None or watch.verdict is None:
            return
        lang, _ = await self._d.locale(scope)
        verdict = watch.verdict
        template = REPORT_DROPPED if verdict.rule in _DROPPED else REPORT_SKIP
        body = template[lang].format(summary=watch.summary, reason=verdict.reason)
        await self._send_result(scope, watch, body, urgency="digest", lang=lang)

    async def on_effect(self, scope: Scope, decision_id: str, outcome: str) -> None:
        """办了的结果：办成、没办成回报；结果不明只记下（W3-0 已发「等我」）。"""
        found = await load_watch(self._d.storage().documents, scope, decision_id)
        if found is None:
            return
        watch = found.value
        if (watch.verdict is None or not watch.verdict.act or watch.reported_at is not None
                or watch.state not in ("judging", "settled")):
            return
        lang, tz = await self._d.locale(scope)
        if outcome == "unknown":
            await self._mark_reported(scope, decision_id)
            return
        if outcome == "done":
            when = when_text(watch.wait_until or self._d.clock(), tz=tz, now=self._d.clock(),
                             lang=lang)
            body = REPORT_DONE[lang].format(when=when, summary=watch.summary)
            body += REPORT_DONE_TAIL[channel_of(watch.action)][lang]
            await self._send_result(scope, watch, body, urgency="digest", lang=lang)
            return
        body = REPORT_FAILED[lang].format(summary=watch.summary)
        await self._send_result(scope, watch, body, urgency="interrupt", lang=lang)

    async def _send_result(self, scope: Scope, watch: SilenceWatch, body: str, *,
                           urgency: str, lang: Lang) -> None:
        """先发回报、再记 ``reported_at`` 并关掉。"""
        await self._d.notifier().notify(scope, Notification(
            kind="result", urgency="interrupt" if urgency == "interrupt" else "digest",
            title=RESULT_TITLE[lang], body=body, ref=watch.decision_id, proactive=False))
        await self._mark_reported(scope, watch.decision_id)

    async def _mark_reported(self, scope: Scope, decision_id: str) -> None:
        """记 ``reported_at``、转 ``closed``（已记的不再记）。"""
        now: datetime = self._d.clock()
        await update_watch(
            self._d.storage(), scope, decision_id,
            lambda cur: w.reported(cur, now)
            if cur.reported_at is None and cur.state in ("judging", "settled") else None)


__all__ = ["SilenceSettler"]
