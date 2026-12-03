"""治理文档的读写：判定、撤回句柄、留痕三个集合；写只经调用方给的事务。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.governance.domain.models import Decision, RecordItem, UndoEntry, stamp
from server.kernel.scope import Label

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore, Page, UnitOfWork

__all__ = ["DECISIONS", "RECORDS", "UNDOS", "GovernanceDocuments", "label_for", "stamp"]

DECISIONS = "governance.decision"
UNDOS = "governance.undo"
RECORDS = "governance.record"

_PAGE = 200


def label_for(scope: Scope) -> Label:
    """治理文档的标签：本隔间、主人自己的。"""
    return Label(scope.compartment, "owner")


async def _all(store: DocumentStore, scope: Scope, collection: str, *,
               where: dict[str, object], order_by: str) -> list[Document]:
    """按条件查，翻完所有页。"""
    out: list[Document] = []
    after: str | None = None
    while True:
        page: Page[Document] = await store.query(
            scope, collection, where=where, order_by=order_by, limit=_PAGE, after=after)
        out.extend(page.items)
        if page.next_after is None:
            return out
        after = page.next_after


class GovernanceDocuments:
    """治理三个集合的读写；留痕只有新建，没有改、删的方法。"""

    async def decision(self, store: DocumentStore, scope: Scope,
                       decision_id: str) -> tuple[Decision, int] | None:
        """读一条判定与它的版本；没有返回 None。"""
        doc = await store.get(scope, DECISIONS, decision_id)
        return None if doc is None else (Decision.from_body(doc.id, doc.body), doc.version)

    async def put_decision(self, uow: UnitOfWork, scope: Scope, d: Decision, *,
                           expected_version: int | None) -> None:
        """新建（``expected_version=None``）或按版本改写一条判定。"""
        await uow.documents.put(scope, DECISIONS, d.id, d.to_body(),
                                label=label_for(scope), expected_version=expected_version)

    async def has_unknown(self, store: DocumentStore, scope: Scope, key: str) -> bool:
        """同一幂等键下有没有一件结果不明、还没拍板的。"""
        page = await store.query(
            scope, DECISIONS, limit=1,
            where={"idempotency_key": key, "waiting": "unknown_outcome", "resolution": None})
        return bool(page.items)

    async def waiting(self, store: DocumentStore, scope: Scope) -> list[Decision]:
        """所有还在「等我」的判定，按 ``created_at`` 升序。"""
        docs = await _all(
            store, scope, DECISIONS, order_by="created_at",
            where={"resolution": None, "waiting": {"$in": ["confirm", "unknown_outcome"]}})
        return [Decision.from_body(d.id, d.body) for d in docs]

    async def undo(self, store: DocumentStore, scope: Scope,
                   undo_id: str) -> tuple[UndoEntry, int] | None:
        """读一个撤回句柄与它的版本；没有返回 None。"""
        doc = await store.get(scope, UNDOS, undo_id)
        return None if doc is None else (UndoEntry.from_body(doc.id, doc.body), doc.version)

    async def put_undo(self, uow: UnitOfWork, scope: Scope, e: UndoEntry, *,
                       expected_version: int | None) -> None:
        """新建或按版本改写一个撤回句柄。"""
        await uow.documents.put(scope, UNDOS, e.id, e.to_body(),
                                label=label_for(scope), expected_version=expected_version)

    async def delete_undo(self, uow: UnitOfWork, scope: Scope, undo_id: str, *,
                          version: int) -> None:
        """按版本删一个撤回句柄（过期清理用）。"""
        await uow.documents.delete(scope, UNDOS, undo_id, expected_version=version)

    async def append_record(self, uow: UnitOfWork, scope: Scope, item: RecordItem) -> None:
        """追加一行留痕；同 id 已存在抛 ``VersionConflict``。"""
        await uow.documents.put(scope, RECORDS, item.id, item.to_body(),
                                label=label_for(scope), expected_version=None)

    async def record(self, store: DocumentStore, scope: Scope,
                     record_id: str) -> RecordItem | None:
        """读一行留痕；没有返回 None。"""
        doc = await store.get(scope, RECORDS, record_id)
        return None if doc is None else RecordItem.from_body(doc.id, doc.body)

    async def records_page(self, store: DocumentStore, scope: Scope, *,
                           after_sort_key: str | None, limit: int) -> list[RecordItem]:
        """留痕新的在前，按 ``(at, id)`` 倒序取一页；``after_sort_key`` 是上一页最后一行的键。"""
        where = None if after_sort_key is None else {"sort_key": {"$lt": after_sort_key}}
        page = await store.query(scope, RECORDS, where=where, order_by="-sort_key",
                                 limit=limit)
        return [RecordItem.from_body(d.id, d.body) for d in page.items]

    async def expired_undos(self, store: DocumentStore, scope: Scope,
                            now: datetime) -> list[tuple[UndoEntry, int]]:
        """``expires_at`` 早于 ``now`` 的撤回句柄（连版本），翻完所有页。"""
        docs = await _all(store, scope, UNDOS, order_by="expires_at",
                          where={"expires_at": {"$lt": stamp(now)}})
        return [(UndoEntry.from_body(d.id, d.body), d.version) for d in docs]

    async def available_undos(self, store: DocumentStore, scope: Scope,
                              now: datetime) -> list[UndoEntry]:
        """还能撤的句柄：``status="available"`` 且 ``expires_at`` 晚于 ``now``，新的在前。"""
        docs = await _all(store, scope, UNDOS, order_by="-created_at",
                          where={"status": "available", "expires_at": {"$gt": stamp(now)}})
        return [UndoEntry.from_body(d.id, d.body) for d in docs]

    async def old_decisions(self, store: DocumentStore, scope: Scope,
                            cutoff: datetime) -> list[tuple[Decision, int]]:
        """``created_at`` 早于 ``cutoff`` 的判定（连版本），翻完所有页。"""
        docs = await _all(store, scope, DECISIONS, order_by="created_at",
                          where={"created_at": {"$lt": stamp(cutoff)}})
        return [(Decision.from_body(d.id, d.body), d.version) for d in docs]
