"""持续查证「盯着」（设计稿第 5.6 节）。

到点（``workflow.TimerFired``，只认 ``steward.inquiry.watch``）：

1. 只处理还在 ``open``、载荷里的时刻与文档的 ``next_check_at`` 对得上的（同一定时投两次只查一次）；
   过了 ``until`` → ``resolved``，不出声。
2. 用途 ``VERIFICATION``：先 ``admit``，不放行就跳过这一天、照常排下一次。
3. 按开的时候清洗过的词搜至多 3 次、读至多 5 页、抽取，取出现最多的取值。
4. 第一次只记基线、不出声；之后没变化只更新文档（**不发事件、不发通知、不写对话**）；有变化：经命令
   总线 ``memory.record``（管家、外部标签、待核实、附出处），写一条管家消息、发一条 ``result`` 通知
   （``below``/``above`` 越线时 ``interrupt``，其余 ``digest``），发 ``InquiryProgressed(read)``。
5. 搜索用不了：连续 3 次才说一次「搜索用不了，先盯不了」并 ``shelved(search_unavailable)``；中间成功就清零。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from server.contexts.steward.inquiry.adapters import documents as store
from server.contexts.steward.inquiry.application.background import bus_recorder
from server.contexts.steward.inquiry.application.check import CheckLimits, record_payload
from server.contexts.steward.inquiry.application.commands import shelved_event
from server.contexts.steward.inquiry.application.deps import (
    BUTLER,
    WATCH_TOPIC,
    due_payload,
    timer_key,
)
from server.contexts.steward.inquiry.application.search import ScrubIncomplete
from server.contexts.steward.inquiry.domain import model as m
from server.contexts.steward.inquiry.domain.sources import is_change, majority
from server.kernel.errors import PlatformError
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.steward.inquiry.application.background import Reporter
    from server.contexts.steward.inquiry.application.check import Checker, CheckRun
    from server.contexts.steward.inquiry.application.deps import InquiryDeps
    from server.kernel.commands import CommandBus
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.models.ports import UsageBudget
    from server.kernel.scope import Scope

_log = logging.getLogger(__name__)
UNAVAILABLE_DAYS = 3
"""搜索连续用不了几次才说、才搁下。"""


class Watcher:
    """「盯着」的到点检查。"""

    def __init__(self, deps: InquiryDeps, checker: Checker, *, reporter: Reporter,
                 budget: Callable[[], UsageBudget], bus: Callable[[], CommandBus]) -> None:
        """注入共用依赖、快查核心、回报、预算与命令总线。"""
        self._d = deps
        self._checker = checker
        self._reporter = reporter
        self._budget = budget
        self._bus = bus

    async def schedule(self, scope: Scope, inq: m.Inquiry) -> None:
        """排下一次检查（同一键只留一个定时）。"""
        assert inq.watch is not None and inq.watch.next_check_at is not None
        await self._d.scheduler().schedule(scope, key=timer_key(inq.id),
                                           at=inq.watch.next_check_at, topic=WATCH_TOPIC,
                                           payload=due_payload(inq.id, inq.watch.next_check_at))

    async def on_timer(self, envelope: EventEnvelope) -> None:
        """到点：认本主题、对得上时刻的才查。"""
        p = envelope.payload
        if p.get("topic") != WATCH_TOPIC:
            return
        due = p["payload"]
        scope = (await self._d.system(envelope.owner_id)).as_actor(BUTLER)
        now = self._d.clock()
        claimed = await store.update(self._d.storage(), scope, str(due["inquiry_id"]),
                                     lambda cur: self._claim(cur, str(due.get("at")), now))
        if claimed is None:
            return
        if claimed.state == "resolved":
            return  # 盯到期了，不出声
        try:
            await self._check(scope, claimed)
        except Exception:
            # 出错也要排下一次（不然这条盯着就悄悄死了），再照常往外抛
            await self._next(scope, claimed.id, lambda w: w, events=())
            raise

    def _claim(self, cur: m.Inquiry, at: str, now: datetime) -> m.Inquiry | None:
        """认领这一次：还开着且时刻对得上 → running；过了期 → resolved；别的不理。"""
        w = cur.watch
        if cur.kind != "watch" or cur.state != "open" or w is None \
                or store.iso(w.next_check_at) != at:
            return None
        if now >= w.until:
            return m.finish_watch(cur, now)
        return m.start(cur)

    async def _check(self, scope: Scope, inq: m.Inquiry) -> None:
        """查一次；预算不放行就跳过这一天。"""
        verdict = await self._budget().admit(scope, UsagePurpose.VERIFICATION)
        if not verdict.allowed:
            _log.info("查证 %s 这一天用量快到上限，跳过", inq.id)
            await self._next(scope, inq.id, lambda w: w, events=())
            return
        sec = self._d.section
        try:
            policy = await self._d.policies.policy(scope, inq.source_text, inq.source_people)
        except ScrubIncomplete:
            _log.warning("查证 %s 的清洗依据取不全，这一天不出网", inq.id)
            await self._unavailable(scope, inq)
            return
        run = await self._checker.run(
            scope, inq, policy, purpose=UsagePurpose.VERIFICATION, commission_id=None,
            labels=(Label(scope.compartment, "owner"),),
            limits=CheckLimits(sec.max_searches, sec.max_reads, sec.check_timeout_seconds),
            record=None)
        if run.unavailable is not None and not run.searches:
            await self._unavailable(scope, inq)
            return
        await self._compare(scope, inq, run)

    async def _compare(self, scope: Scope, inq: m.Inquiry, run: CheckRun) -> None:
        """和上一次比：第一次记基线；没变化只记次数；有变化记忆、回报、发事件。"""
        assert inq.watch is not None
        w = inq.watch
        key = majority(run.keys)
        changed = is_change(w.rule, w.threshold, w.last_key, key)
        baseline = w.baseline_key if w.baseline_key is not None else key

        def advance(cur: m.WatchState) -> m.WatchState:
            """次数加一、记下这次的取值、搜索用不了的连续次数清零。"""
            return replace(cur, checks=cur.checks + 1, changes=cur.changes + int(changed),
                           baseline_key=baseline, last_key=key or cur.last_key,
                           unavailable_streak=0)

        if not changed:
            await self._next(scope, inq.id, advance, events=())
            return
        finding = next(f for f in run.findings if f.value_key == key)
        record = bus_recorder(self._bus, scope, f"inquiry:{inq.id}:{w.checks + 1}")
        try:
            await record(record_payload(inq, finding.source.url, finding.text))
        except PlatformError as exc:
            _log.warning("查证 %s 的变化没记进记忆（%s），照常回报", inq.id, exc.code)
        done = await self._next(scope, inq.id, advance, events=(
            ("steward.InquiryProgressed", {"inquiry_id": inq.id, "step": "read", "count": 1}),),
            findings=tuple(run.findings))
        if done is not None:
            hit = w.rule != "changed"
            await self._reporter.report(
                scope, done, f"盯着的「{inq.question[:60]}」有变化了：查到的说法记成了待核实，"
                "出处在卡片上。不替你下单。", urgency="interrupt" if hit else "digest")

    async def _unavailable(self, scope: Scope, inq: m.Inquiry) -> None:
        """搜索用不了：连续 3 次才说一次并搁下。"""
        assert inq.watch is not None
        streak = inq.watch.unavailable_streak + 1
        if streak < UNAVAILABLE_DAYS:
            await self._next(scope, inq.id, lambda w: replace(w, unavailable_streak=streak),
                             events=())
            return

        def change(cur: m.Inquiry) -> m.Inquiry | None:
            """还在跑的才搁下。"""
            if cur.state != "running" or cur.watch is None:
                return None
            return m.shelve(replace(cur, watch=replace(cur.watch, unavailable_streak=streak,
                                                       next_check_at=None)),
                            "search_unavailable")

        done = await store.update(self._d.storage(), scope, inq.id, change,
                                  events=lambda i: [shelved_event(i, "search_unavailable")])
        if done is not None:
            await self._reporter.report(
                scope, done, f"搜索用不了，「{inq.question[:60]}」先盯不了；搜索接好后可以再开。")

    async def _next(self, scope: Scope, inquiry_id: str,
                    advance: Callable[[m.WatchState], m.WatchState], *,
                    events: tuple[tuple[str, dict[str, Any]], ...],
                    findings: tuple[m.Finding, ...] | None = None) -> m.Inquiry | None:
        """这一次查完：回到 open、排下一次（同一事务发事件）。"""
        nxt = self._d.clock() + self._d.interval()

        def change(cur: m.Inquiry) -> m.Inquiry | None:
            """还在跑的才回到等下一次。"""
            if cur.state != "running" or cur.watch is None:
                return None
            w = replace(advance(cur.watch), next_check_at=nxt)
            extra: dict[str, Any] = {} if findings is None else {"findings": findings}
            return m.pause(replace(cur, watch=w, **extra))

        done = await store.update(self._d.storage(), scope, inquiry_id, change,
                                  events=lambda _: list(events))
        if done is not None:
            await self.schedule(scope, done)
        return done


__all__ = ["UNAVAILABLE_DAYS", "Watcher"]
