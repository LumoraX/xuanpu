"""订阅闸门事件，维护拟稿的 ``pending`` / ``draft`` / ``discarded``（N1 稿第 5.2 节）。

| 事件 | 做什么 |
| --- | --- |
| ``governance.DecisionRequested``（``confirm``，带 ``draft_ref``） | 拟稿 ``draft`` → ``pending``，记判定号与 ``wait_until`` |
| ``governance.SilenceScheduled`` | 在等的拟稿记 ``wait_until`` 与 ``on_silence`` |
| ``governance.DecisionMade``（``rejected``） | 主人拒绝 = 丢稿（``discarded``） |
| ``governance.DecisionWithdrawn`` | 回到 ``draft``（判定作废） |
| ``governance.SilenceSettled``（``act=false``） | 久不回不办：回到 ``draft`` |

批准与久不回办由门后执行调发送命令，这里不管。处理器幂等：状态已对就是空操作。只按事件类型名
订阅、按载荷字典读，不 import 治理上下文。一个处理器名处理这五种事件，共用这位主人的游标与顺序。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.application.commands import append
from server.contexts.outbound.domain.draft import (
    back_to_draft,
    discard,
    mark_pending,
    set_silence,
)
from server.contexts.outbound.events import DraftDiscarded
from server.kernel.scope import OwnerId

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.outbound.application.ports import OutboundPorts
    from server.contexts.outbound.domain.draft import OutboundDraft
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

HANDLER_NAME = "outbound.decisions"
"""处理器名（五种事件共用）。"""

ACTOR_ID = "outbound.decisions"
"""订阅时系统作用域的执行者 id。"""

EVENTS = ("governance.DecisionRequested", "governance.SilenceScheduled",
          "governance.DecisionMade", "governance.DecisionWithdrawn",
          "governance.SilenceSettled")
"""订阅的事件。"""


def _time(raw: Any) -> datetime | None:
    """载荷里的时间字串还原成时间。"""
    return None if raw is None else datetime.fromisoformat(str(raw))


class DraftDecisions:
    """把闸门的结论记到拟稿上。"""

    def __init__(self, ports: OutboundPorts) -> None:
        """注入端口包。"""
        self._ports = ports
        self._routes: dict[str, Callable[[Scope, dict[str, Any]], Awaitable[None]]] = {
            "governance.DecisionRequested": self._requested,
            "governance.SilenceScheduled": self._scheduled,
            "governance.DecisionMade": self._made,
            "governance.DecisionWithdrawn": self._withdrawn,
            "governance.SilenceSettled": self._settled,
        }

    async def handle(self, envelope: EventEnvelope) -> None:
        """处理一条事件；不是这五种的什么都不做。"""
        route = self._routes.get(envelope.type)
        if route is None:
            return
        scope = await self._ports.issuer().system(OwnerId(envelope.owner_id), actor_id=ACTOR_ID)
        await route(scope, envelope.payload)

    async def _update(self, scope: Scope, decision_id: str,
                      change: Callable[[OutboundDraft], OutboundDraft | None],
                      discarded: bool = False) -> None:
        """按判定号找在等的拟稿，``change`` 交回新稿就写回（交回 ``None`` 是空操作）。"""
        async with self._ports.storage().unit_of_work(scope) as uow:
            docs = OutboundDocuments(uow.documents)
            stored = await docs.draft_by_decision(scope, decision_id)
            if stored is None or stored.value.state != "pending":
                return
            new = change(stored.value)
            if new is None:
                return
            await docs.put_draft(scope, new, expected=stored.version)
            if discarded:
                append(uow, "outbound.DraftDiscarded", DraftDiscarded(
                    draft_id=new.id, by="owner", decision_id=decision_id), new.label)

    async def _requested(self, scope: Scope, payload: dict[str, Any]) -> None:
        """停在门前：``draft`` 的稿记成 ``pending``（作废过的判定、已不在 ``draft`` 的不动）。"""
        draft_ref = payload.get("draft_ref")
        if payload.get("kind") != "confirm" or not draft_ref:
            return
        decision_id = str(payload["decision_id"])
        async with self._ports.storage().unit_of_work(scope) as uow:
            docs = OutboundDocuments(uow.documents)
            stored = await docs.draft(scope, str(draft_ref))
            if stored is None:
                logger.warning("判定 %s 指向的拟稿不在", decision_id)
                return
            draft = stored.value
            if draft.state != "draft" or decision_id in draft.superseded:
                return
            pending = mark_pending(draft, decision_id, wait_until=_time(payload.get("wait_until")),
                                   now=self._ports.clock())
            await docs.put_draft(scope, pending, expected=stored.version)

    async def _scheduled(self, scope: Scope, payload: dict[str, Any]) -> None:
        """久不回排上了：记到点时刻与打算。"""
        wait_until = _time(payload.get("wait_until"))
        on_silence = payload.get("on_silence")
        if wait_until is None or on_silence not in ("do", "skip"):
            return
        now = self._ports.clock()
        await self._update(scope, str(payload["decision_id"]), lambda d: set_silence(
            d, wait_until=wait_until, on_silence=on_silence, now=now))

    async def _made(self, scope: Scope, payload: dict[str, Any]) -> None:
        """主人拒绝 = 丢稿；批准由门后执行发送。"""
        if payload.get("resolution") != "rejected":
            return
        now = self._ports.clock()
        await self._update(scope, str(payload["decision_id"]), lambda d: discard(d, now=now),
                           discarded=True)

    async def _withdrawn(self, scope: Scope, payload: dict[str, Any]) -> None:
        """收回了：回到 ``draft``（管家改稿时处理函数已改过，这里是空操作）。"""
        now = self._ports.clock()
        await self._update(scope, str(payload["decision_id"]),
                           lambda d: back_to_draft(d, now=now))

    async def _settled(self, scope: Scope, payload: dict[str, Any]) -> None:
        """久不回不办：回到 ``draft``；办由门后执行发送。"""
        if payload.get("act") is not False:
            return
        now = self._ports.clock()
        await self._update(scope, str(payload["decision_id"]),
                           lambda d: back_to_draft(d, now=now))


__all__ = ["ACTOR_ID", "EVENTS", "HANDLER_NAME", "DraftDecisions"]
