"""跑一件一次性的查证（当轮的 ``inquiry_check`` 与「更多」开的后台查证共用）。

``open → running``（记下用途与委托）→ 快查 → ``resolved``，同一事务发 ``InquiryProgressed``（搜了、读了）
与 ``InquiryResolved``。查证在跑时被主人取消了：结果不覆盖取消（读改写时状态已不是 ``running``）。
搜索用不了（``SearchUnavailable``）且什么都没查到：``shelved(search_unavailable)``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from server.contexts.steward.inquiry.adapters import documents as store
from server.contexts.steward.inquiry.application.check import CheckLimits, CheckRun
from server.contexts.steward.inquiry.application.commands import shelved_event, started
from server.contexts.steward.inquiry.domain import model as m

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from server.contexts.steward.domain.search_terms import ScrubPolicy
    from server.contexts.steward.inquiry.application.check import Checker
    from server.contexts.steward.inquiry.application.deps import InquiryDeps
    from server.kernel.connectors.sources import Observation
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RunPlan:
    """这一次怎么跑：用途、委托、标签、时长、记忆怎么记、读到的页交给谁。"""

    purpose: UsagePurpose
    commission_id: str | None
    labels: Sequence[Label]
    timeout: float
    record: Callable[[dict[str, Any]], Awaitable[str | None]] | None
    on_page: Callable[[Observation], object] | None = None


def resolved_events(inq: m.Inquiry, run: CheckRun) -> list[tuple[str, dict[str, Any]]]:
    """查完要发的事件：搜了几次、读了几页、查证完了。"""
    events: list[tuple[str, dict[str, Any]]] = []
    if run.searches:
        events.append(("steward.InquiryProgressed",
                       {"inquiry_id": inq.id, "step": "searched", "count": run.searches}))
    if run.extractions:
        events.append(("steward.InquiryProgressed",
                       {"inquiry_id": inq.id, "step": "read", "count": run.extractions}))
    events.append(resolved_event(inq))
    return events


def resolved_event(inq: m.Inquiry) -> tuple[str, dict[str, Any]]:
    """``InquiryResolved``：几条发现、记进记忆的断言号、几处说法一致。"""
    return ("steward.InquiryResolved", {
        "inquiry_id": inq.id, "findings": len(inq.findings),
        "assertion_ids": [f.assertion_id for f in inq.findings if f.assertion_id],
        "agreeing_sources": inq.agreeing_sources})


class OnceRunner:
    """跑一件一次性的查证。"""

    def __init__(self, deps: InquiryDeps, checker: Checker) -> None:
        """注入共用依赖与快查核心。"""
        self._d = deps
        self._checker = checker

    async def run(self, scope: Scope, inquiry_id: str, policy: ScrubPolicy,
                  plan: RunPlan) -> tuple[m.Inquiry, CheckRun] | None:
        """跑一件；不在 ``open``（已跑过、被取消）交回 None。"""
        storage = self._d.storage()
        purpose: m.Purpose = "owner_task" if plan.purpose.value == "owner_task" \
            else "verification"

        def begin(cur: m.Inquiry) -> m.Inquiry | None:
            """只有 open 的才开始。"""
            if cur.state != "open":
                return None
            return started(cur, purpose=purpose, commission_id=plan.commission_id)

        inq = await store.update(storage, scope, inquiry_id, begin)
        if inq is None:
            return None
        sec = self._d.section
        try:
            run = await self._checker.run(
                scope, inq, policy, purpose=plan.purpose, commission_id=plan.commission_id,
                labels=plan.labels,
                limits=CheckLimits(sec.max_searches, sec.max_reads, plan.timeout),
                record=plan.record, on_page=plan.on_page)
        except Exception:
            # 模型没配、用量到顶、闸门拒了……：先把这件记成失败（不让它永远停在 running），再照常往外抛
            await self._fail(scope, inquiry_id)
            raise
        done = await self._finish(scope, inquiry_id, run)
        return (done, run) if done is not None else None

    async def _fail(self, scope: Scope, inquiry_id: str) -> None:
        """跑到一半出错：还在跑的记成失败。"""
        now = self._d.clock()
        await store.update(self._d.storage(), scope, inquiry_id,
                           lambda cur: m.fail(cur, now) if cur.state == "running" else None)

    async def _finish(self, scope: Scope, inquiry_id: str, run: CheckRun) -> m.Inquiry | None:
        """收尾：查到了或查过了 → resolved；搜索用不了且没查到 → shelved(search_unavailable)。"""
        now = self._d.clock()
        out: list[tuple[str, dict[str, Any]]] = []

        def change(cur: m.Inquiry) -> m.Inquiry | None:
            """只收尾还在跑的（跑的时候被取消了就不覆盖）。"""
            if cur.state != "running":
                return None
            scrubbed = dict(cur.scrubbed)
            for reason, n in run.scrubbed.items():
                scrubbed[reason] = scrubbed.get(reason, 0) + n
            cur = replace(cur, scrubbed=tuple(sorted(scrubbed.items())))
            if run.unavailable is not None and not run.searches:
                shelved = m.shelve(cur, "search_unavailable")
                out[:] = [shelved_event(shelved, "search_unavailable")]
                return shelved
            done = m.resolve(cur, findings=tuple(run.findings), agreeing=run.agreeing,
                             searches=run.searches, reads=run.reads, now=now)
            out[:] = resolved_events(done, run)
            return done

        done = await store.update(self._d.storage(), scope, inquiry_id, change,
                                  events=lambda _: out)
        if done is None:
            _log.info("查证 %s 跑完时已不在跑（被取消），结果不覆盖", inquiry_id)
        return done


__all__ = ["OnceRunner", "RunPlan", "resolved_event", "resolved_events"]
