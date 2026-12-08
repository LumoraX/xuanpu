"""「更多」里主人开的一次性查证在后台跑（设计稿第 5.3 节末）。

订阅本线的 ``InquiryOpened(trigger=owner_form, kind=once)``：用途 ``VERIFICATION``（快到用量上限先停：不搜，
记成 ``shelved(budget)`` 并照实说一句）；跑同样的快查（时长 ``background_timeout_seconds``），查到的经
命令总线 ``memory.record`` 记成待核实；完了写一条管家消息（``proactive=False``，有发现时标签 external，
带 ``InquiryCard``），发一条 ``Notification(kind="result", urgency="digest", proactive=False)``。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from server.contexts.steward.application.butler_messages import post_butler_message
from server.contexts.steward.inquiry.adapters import documents as store
from server.contexts.steward.inquiry.application.commands import shelved_event
from server.contexts.steward.inquiry.application.deps import BUTLER
from server.contexts.steward.inquiry.application.report import BUDGET_TEXT, card_of, owner_text
from server.contexts.steward.inquiry.application.run import RunPlan
from server.contexts.steward.inquiry.application.search import ScrubIncomplete
from server.contexts.steward.inquiry.domain import model as m
from server.kernel.gate.ports import Origin
from server.kernel.models.ports import UsagePurpose
from server.kernel.notify.ports import Notification
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.inquiry.application.deps import InquiryDeps
    from server.contexts.steward.inquiry.application.run import OnceRunner
    from server.kernel.commands import CommandBus
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.models.ports import UsageBudget
    from server.kernel.notify.ports import Notifier
    from server.kernel.scope import Scope

_log = logging.getLogger(__name__)


def bus_recorder(bus: Callable[[], CommandBus], scope: Scope,
                 key: str) -> Callable[[dict[str, Any]], Awaitable[str | None]]:
    """不在一轮里时记待核实：以管家作用域经命令总线派 ``memory.record``，标签外部。

    幂等键是「``key``:第几条」：同一件事重投（调研成果、盯着的同一次检查）不会把记忆写两遍。
    """
    count = iter(range(1, 10_000))

    async def record(payload: dict[str, Any]) -> str | None:
        """记一条，交回断言号；被拒交回 None。"""
        result = await bus().dispatch(scope, "memory.record", payload,
                                      labels=(Label(scope.compartment, "external"),),
                                      origin=Origin.BUTLER_DRAFTED,
                                      idempotency_key=f"{key}:{next(count)}")
        return str(result.data["id"]) if result.ok and "id" in result.data else None

    return record


class Reporter:
    """后台查证的回报：写管家消息、发通知。"""

    def __init__(self, *, docs: StewardDocuments, notifier: Callable[[], Notifier],
                 deps: InquiryDeps) -> None:
        """注入管家文档、通知线与共用依赖。"""
        self._docs = docs
        self._notifier = notifier
        self._d = deps

    async def report(self, scope: Scope, inq: m.Inquiry, text: str, *,
                     urgency: str = "digest") -> None:
        """写一条管家消息（带卡片）并发一条 ``result`` 通知；有外来发现时标签 external。"""
        label = Label(scope.compartment, "external" if inq.findings else "owner")
        await post_butler_message(self._docs, scope, text=text, clock=self._d.clock,
                                  proactive=False, cards=(card_of(inq),), label=label)
        await self._notifier().notify(scope, Notification(
            kind="result", urgency=urgency, title="查证", body=text,  # type: ignore[arg-type]
            ref=inq.id, proactive=False))


class Background:
    """「更多」里主人开的一次性查证，以及管家主动发起的后台缺口补全。"""

    def __init__(self, deps: InquiryDeps, runner: OnceRunner, *, reporter: Reporter,
                 budget: Callable[[], UsageBudget], bus: Callable[[], CommandBus]) -> None:
        """注入共用依赖、一次性查证的跑法、回报、预算与命令总线。"""
        self._d = deps
        self._runner = runner
        self._reporter = reporter
        self._budget = budget
        self._bus = bus

    async def on_opened(self, envelope: EventEnvelope) -> None:
        """执行主人填表开的查证，以及管家主动发起的后台档案补全（``trigger=gap`` 且 ``background=True``）。"""
        p = envelope.payload
        trigger = p["trigger"]
        if p["kind"] != "once" or trigger not in ("owner_form", "gap"):
            return
        scope = (await self._d.system(envelope.owner_id)).as_actor(BUTLER)
        inquiry_id = str(p["inquiry_id"])
        found = await store.load(self._d.storage().documents, scope, inquiry_id)
        if found is None or found.value.state != "open":
            return
        if trigger == "gap" and not found.value.background:
            return
        verdict = await self._budget().admit(scope, UsagePurpose.VERIFICATION)
        if not verdict.allowed:
            if trigger == "owner_form":
                await self._shelve_for_budget(scope, inquiry_id)
            else:
                await self._shelve(scope, inquiry_id, "budget")
            return
        try:
            policy = await self._d.policies.policy(scope, found.value.source_text,
                                                   found.value.source_people)
        except ScrubIncomplete:
            _log.warning("查证 %s 的清洗依据取不全，不出网", inquiry_id)
            done = await self._shelve(scope, inquiry_id, "search_unavailable")
            if done is not None and trigger == "owner_form":
                await self._reporter.report(
                    scope, done, f"「{done.question[:60]}」：记忆太多，没法确认搜索词不带别人的"
                    "私事，这次先没去外面查。")
            return
        plan = RunPlan(purpose=UsagePurpose.VERIFICATION, commission_id=None,
                       labels=(Label(scope.compartment, "owner"),),
                       timeout=self._d.section.background_timeout_seconds,
                       record=bus_recorder(self._bus, scope, f"inquiry:{inquiry_id}"))
        out = await self._runner.run(scope, inquiry_id, policy, plan)
        if out is not None and (trigger == "owner_form" or out[0].findings):
            await self._reporter.report(scope, out[0], owner_text(out[0]))

    async def _shelve_for_budget(self, scope: Scope, inquiry_id: str) -> None:
        """快到用量上限：不搜，记成线索并照实说一句。"""
        done = await self._shelve(scope, inquiry_id, "budget")
        if done is not None:
            await self._reporter.report(scope, done, f"「{done.question[:60]}」：{BUDGET_TEXT}")

    async def _shelve(self, scope: Scope, inquiry_id: str,
                      reason: m.ShelvedReason) -> m.Inquiry | None:
        """还开着的搁下（同一事务发 ``InquiryShelved``）。"""
        return await store.update(
            self._d.storage(), scope, inquiry_id,
            lambda cur: m.shelve(cur, reason) if cur.state == "open" else None,
            events=lambda i: [shelved_event(i, reason)])


__all__ = ["Background", "Reporter", "bus_recorder"]
