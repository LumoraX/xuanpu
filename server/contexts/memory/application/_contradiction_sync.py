"""矛盾投影的同步（N5 设计稿 5.4 时机一节）：账本每次写到单值谓词，在同一事务里重算这一组。

- 新出现 → 建 ``open`` 的矛盾、发 ``ContradictionFound``；
- 已有在开的 → 更新卷进来的断言；
- 不同值减到 1 个 → ``resolved``，留剩下那条，发 ``ContradictionResolved``；
- 主人裁决过「都对」的，值的集合指纹相同就不重开，出现新值才再开一条。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ulid import ULID

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.map_docs import ContradictionDoc
from server.contexts.memory.domain.contradictions import Member, conflict, values_digest
from server.contexts.memory.domain.relations import strictest
from server.contexts.memory.events import ContradictionFound, ContradictionResolved

if TYPE_CHECKING:
    from server.contexts.memory.adapters.map_docs import MapDocs
    from server.contexts.memory.application import Clock
    from server.contexts.memory.application._name_book import NameBooks
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.domain.model import AssertionRecord
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, UnitOfWork

__all__ = ["ContradictionSync", "new_contradiction_id"]


def new_contradiction_id() -> str:
    """矛盾 id：``ctr_`` 加 ULID。"""
    return f"ctr_{ULID()}"


class ContradictionSync:
    """单值谓词一组断言的矛盾重算。"""

    def __init__(self, *, clock: Clock, entities: Entities, maps: MapDocs,
                 books: NameBooks | None = None) -> None:
        """注入时钟、实体服务、投影文档与可选的名册（有就不翻全部实体）。"""
        self._books = books
        self._clock = clock
        self._entities = entities
        self._maps = maps
        self._docs = MemoryDocuments()

    async def group(self, store: DocumentStore, scope: Scope, subject_id: str,
                    predicate: str) -> list[AssertionRecord]:
        """同主语、同谓词、在用、同隔间的断言，按建立时间。"""
        rows = await self._docs.all_assertions(store, scope, where={
            "subject_id": subject_id, "predicate": predicate, "state": "active"},
            order_by="created_at")
        return [a for a, _ in rows if a.current.label.compartment == scope.compartment]

    async def members(self, store: DocumentStore, scope: Scope,
                      rows: list[AssertionRecord]) -> list[Member]:
        """断言转成判定用的成员：值对得上的实体 id 一并带上。"""
        out: list[Member] = []
        for a in rows:
            cur = a.current
            entity_id: str | None = None
            if cur.value.startswith("ent_"):
                found = await self._entities.lookup(store, scope, cur.value)
                entity_id = None if found is None else found.id
            elif self._books is not None:
                entity_id = (await self._books.get(scope)).entity(cur.value)
            else:
                exact = await self._entities.exact(store, scope, cur.value)
                entity_id = exact[0].id if len(exact) == 1 else None
            out.append(Member(a.id, cur.value, cur.valid_from, cur.valid_to, entity_id))
        return out

    async def recheck(self, uow: UnitOfWork, scope: Scope, subject_id: str,
                      predicate: str) -> None:
        """重算一组：建、更新、了结或不动。"""
        store = uow.documents
        rows = await self.group(store, scope, subject_id, predicate)
        found = conflict(await self.members(store, scope, rows)) if len(rows) > 1 else None
        docs = await self._maps.contradictions(store, scope, {
            "subject_id": subject_id, "predicate": predicate})
        opened = [d for d in docs if d.state == "open"]
        if found is None:
            kept = rows[0].id if len(rows) == 1 else None
            for d in opened:
                await self._resolve(uow, scope, d, kept=kept, dismissed=None)
            return
        label = strictest(a.current.label for a in rows if a.id in found.assertion_ids)
        if opened:
            await self._maps.put_contradiction(uow, scope, replace(
                opened[0], assertion_ids=found.assertion_ids, label=label))
            return
        digest = values_digest(found.values)
        if any(d.dismissed_values == digest for d in docs):
            return  # 主人说过这组说法都对：同样的几种值不重开
        doc = ContradictionDoc(
            id=new_contradiction_id(), subject_id=subject_id, predicate=predicate,
            assertion_ids=found.assertion_ids, state="open", kept_assertion_id=None,
            dismissed_values=None, found_at=self._clock(), resolved_at=None, label=label)
        await self._maps.put_contradiction(uow, scope, doc)
        uow.events.append("memory.ContradictionFound", ContradictionFound(
            contradiction_id=doc.id, subject_id=subject_id, predicate=predicate,
            assertion_ids=list(doc.assertion_ids)).model_dump(mode="json"), label=label)

    async def _resolve(self, uow: UnitOfWork, scope: Scope, d: ContradictionDoc, *,
                       kept: str | None, dismissed: str | None) -> None:
        """了结一处矛盾并发 ``ContradictionResolved``。"""
        await self._maps.put_contradiction(uow, scope, replace(
            d, state="resolved", kept_assertion_id=kept, dismissed_values=dismissed,
            resolved_at=self._clock()))
        uow.events.append("memory.ContradictionResolved", ContradictionResolved(
            contradiction_id=d.id, kept_assertion_id=kept).model_dump(mode="json"),
            label=d.label)

    async def dismiss(self, uow: UnitOfWork, scope: Scope, d: ContradictionDoc) -> None:
        """主人裁决「都对」：了结，记下当时那组值的指纹。"""
        rows = await self.group(uow.documents, scope, d.subject_id, d.predicate)
        found = conflict(await self.members(uow.documents, scope, rows))
        values = found.values if found is not None else tuple(a.current.value for a in rows)
        await self._resolve(uow, scope, d, kept=None, dismissed=values_digest(values))

    async def strip(self, uow: UnitOfWork, scope: Scope, assertion_id: str) -> None:
        """一条断言被忘掉：从全部矛盾（不分主语与隔间，含已了结的）里拿掉它的 id，投影里不留它。

        合并搬过主语的断言可能还在原主语的矛盾里，所以按 id 扫全部。卷进来的说法变了，「都对」的
        值指纹一并清掉（忘掉之后指纹也不该还能对出那组值）。
        """
        for d in await self._maps.contradictions(uow.documents, scope, every=True):
            if assertion_id in d.assertion_ids:
                kept = None if d.kept_assertion_id == assertion_id else d.kept_assertion_id
                await self._maps.put_contradiction(uow, scope, replace(
                    d, assertion_ids=tuple(i for i in d.assertion_ids if i != assertion_id),
                    kept_assertion_id=kept, dismissed_values=None))

    async def entity_forgotten(self, uow: UnitOfWork, scope: Scope, entity_id: str) -> None:
        """忘掉实体：以它为主语的矛盾全删（断言已删光，矛盾留着没有意义）。"""
        for d in await self._maps.contradictions(uow.documents, scope,
                                                 {"subject_id": entity_id}, every=True):
            await self._maps.delete_contradiction(uow, scope, d.id)
