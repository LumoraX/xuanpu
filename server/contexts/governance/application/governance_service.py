"""治理的公开入口 ``GovernanceService``：等主人定的事、留痕翻页、撤回（规范第 7.7 节）。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.governance.adapters.documents import RECORDS, GovernanceDocuments
from server.contexts.governance.api import PendingDecision, Record
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from server.contexts.governance.application import Provider
    from server.contexts.governance.domain.models import Decision, RecordItem
    from server.kernel.commands import CommandResult
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

MIN_LIMIT = 1
MAX_LIMIT = 200


def _to_record(item: RecordItem) -> Record:
    """留痕行转成对外的 ``Record``。"""
    return Record(id=item.id, at=item.at, actor=item.actor, action=item.action,
                  summary=item.summary, undo_id=item.undo_id, effect=item.effect,
                  target=item.target, origin=item.origin, outcome=item.outcome,
                  decision_id=item.decision_id, verdict=item.verdict, basis=item.basis)


def _to_pending(d: Decision) -> PendingDecision:
    """在等的判定转成「等我」的一项。

    第二版的五个字段只对等确认的判定填（结果不明的那件没有到点、拟稿可言，全为 None）。
    """
    base = PendingDecision(decision_id=d.id, summary=d.summary, created_at=d.created_at,
                           commission_id=d.commission_id)
    if d.waiting != "confirm":
        return base
    return replace(base, wait_until=d.wait_until, on_silence=d.on_silence, basis=d.basis,
                   draft_ref=d.draft_ref, action=d.action)


class GovernanceService:
    """满足 ``GovernanceApi``：读判定与留痕，撤回转给撤回登记处。"""

    def __init__(self, *, storage: Provider[Storage], undo: UndoRegistry) -> None:
        """注入存储（延迟取）与撤回登记处。"""
        self._storage = storage
        self._undo = undo
        self._docs = GovernanceDocuments()

    async def pending_decisions(self, scope: Scope) -> list[PendingDecision]:
        """还在「等我」的判定，按创建时间升序。"""
        waiting = await self._docs.waiting(self._storage().documents, scope)
        return [_to_pending(d) for d in waiting]

    async def records(self, scope: Scope, *, after: str | None = None,
                      limit: int = 50) -> list[Record]:
        """留痕新的在前；``after`` 不认识抛 ``NotFoundError``，``limit`` 越界抛 ``ValueError``。"""
        if not MIN_LIMIT <= limit <= MAX_LIMIT:
            raise ValueError(f"limit 要在 {MIN_LIMIT} 到 {MAX_LIMIT} 之间，收到 {limit}")
        store = self._storage().documents
        after_key: str | None = None
        if after is not None:
            anchor = await store.get(scope, RECORDS, after)
            if anchor is None:
                raise NotFoundError(f"没有这条留痕：{after}")
            after_key = anchor.body["sort_key"]
        items = await self._docs.records_page(
            store, scope, after_sort_key=after_key, limit=limit)
        return [_to_record(i) for i in items]

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """撤回一件做过的事，交给撤回登记处。"""
        return await self._undo.undo(scope, undo_id)
