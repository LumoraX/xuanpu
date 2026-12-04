"""关系版图的投影钩子 ``MapProjection``（N5 设计稿 5.1–5.5、5.7）。

账本、实体、合并与忘掉在自己的事务里调这里的钩子，投影（边、矛盾、向量标记）与断言同提交、同回滚。
段关着时组合根不造它，账本里 ``projection is None``，第一版的每个事务逐字不变。

边从断言算（``rel.*``、``works_at``、提及）；一条断言撑起的边主语都是它的主语，所以拿掉一条断言只要
查它主语出发的边。提及只从随手记、最近在忙、职业这类自由文字（连同主语名）里认，免得通讯录导入每条都翻一遍全部名字。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION, MemoryIndex
from server.contexts.memory.adapters.map_docs import MapDocs
from server.contexts.memory.application._contradiction_sync import ContradictionSync
from server.contexts.memory.application._name_book import NameBook, NameBooks
from server.contexts.memory.domain.mentions import NameMatcher, eligible_name
from server.contexts.memory.domain.model import SELF_ID
from server.contexts.memory.domain.names import normalize
from server.contexts.memory.domain.predicates import is_relation, is_single_valued
from server.contexts.memory.domain.relations import (
    MENTIONS,
    Edge,
    name_node_id,
    relation_id,
    strictest,
    weakest,
)
from server.contexts.memory.events import RelationLinked, RelationUnlinked

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from server.contexts.memory.application import Clock, Provider
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.application.vector_marks import AssertionVectors, VectorMarks
    from server.contexts.memory.domain.model import AssertionRecord, EntityRecord
    from server.contexts.memory.domain.relations import EdgeBy, NodeKind
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage, UnitOfWork

__all__ = ["MapProjection", "Want", "mention_source"]

_REVERSE_HITS = 200
"""新名字出现时，按名字检索至多重算几条断言。"""

type Want = tuple[str, str, NodeKind]
"""一条断言想要的边：（谓词，客体 id，客体种类）。"""


def mention_source(predicate: str) -> bool:
    """这条断言的值里要不要认提及：随手记、最近在忙、职业。"""
    return predicate.startswith("note.") or predicate in ("current_focus", "occupation")


def _by(scope: Scope) -> EdgeBy:
    """非推演边的来历：主人本人连的是 owner，其余是 butler。"""
    return "owner" if scope.actor.kind == "owner" else "butler"


class MapProjection:
    """关系、矛盾、向量标记三样投影的钩子。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock, entities: Entities,
                 vectors: VectorMarks | None = None, erase_only: bool = False,
                 dropper: AssertionVectors | None = None) -> None:
        """注入存储（延迟取）、时钟、实体服务与可选的向量标记钩子。

        ``erase_only``：段关着时的最小删除钩子——不建任何投影，只在撤回、忘掉断言与忘掉实体时把开段那些
        日子留下的边、矛盾里的 id、向量与标记删干净（``dropper`` 删向量与标记）。
        """
        self.erase_only = erase_only
        self.dropper = dropper
        self._storage = storage
        self._entities = entities
        self._docs = MemoryDocuments()
        self.maps = MapDocs()
        self.books = NameBooks(storage)
        self.contradictions = ContradictionSync(clock=clock, entities=entities, maps=self.maps,
                                                books=self.books)
        self.vectors = vectors

    # ---- 断言 ----

    async def assertion_changed(self, uow: UnitOfWork, scope: Scope,
                                old: AssertionRecord | None,
                                new: AssertionRecord | None) -> None:
        """一条断言新记、改、证实、撤回、恢复、搬主语或忘掉之后：同步边、矛盾与向量标记。"""
        if self.erase_only:
            gone = old if new is None else new
            if gone is not None and (new is None or new.state != "active"):
                await self._erase(uow, scope, gone)
            return
        if old is not None and old.current.predicate == "works_at":
            self.books.invalidate(scope)  # 名字节点可能少了一个
        await self._sync_edges(uow, scope, old, new)
        groups = {(r.current.subject_id, r.current.predicate) for r in (old, new)
                  if r is not None and is_single_valued(r.current.predicate)}
        if new is None and old is not None and is_single_valued(old.current.predicate):
            await self.contradictions.strip(uow, scope, old.id)
        for subject_id, predicate in sorted(groups):
            await self.contradictions.recheck(uow, scope, subject_id, predicate)
        if self.vectors is not None:
            await self.vectors.assertion_changed(uow, scope, old, new)

    async def _sync_edges(self, uow: UnitOfWork, scope: Scope, old: AssertionRecord | None,
                          new: AssertionRecord | None, book: NameBook | None = None) -> None:
        """按这条断言想要的边与它现在撑着的边做差。"""
        rec = new if new is not None else old
        if rec is None:
            return
        live = new if new is not None and new.state == "active" else None
        wants = await self.wants(uow.documents, scope, live, book) if live is not None else []
        want_ids = {relation_id(live.current.subject_id, p, o): (p, o, k)
                    for p, o, k in wants} if live is not None else {}
        subjects = {r.current.subject_id for r in (old, new) if r is not None}
        # 拿掉断言（撤回、忘掉）时不分隔间：忘掉实体会连带别的隔间里它的断言
        every = live is None
        held = [e for e in await self.maps.edges(uow.documents, scope,
                                                 {"subject_id": {"$in": sorted(subjects)}},
                                                 every=every)
                if rec.id in e.assertion_ids]
        for e in held:
            if e.id not in want_ids:
                await self._drop_support(uow, scope, e, rec.id, every=every)
        held_ids = {e.id for e in held}
        for edge_id, (predicate, object_id, kind) in want_ids.items():
            if edge_id not in held_ids and live is not None:
                await self._add_support(uow, scope, live, predicate, object_id, kind)
            elif live is not None:
                await self._refresh(uow, scope, edge_id, {live.id: live})

    async def resync(self, uow: UnitOfWork, scope: Scope, rec: AssertionRecord) -> None:
        """重建用：按这条在用断言重算它的边（幂等）。"""
        await self._sync_edges(uow, scope, rec, rec)

    async def wants(self, store: DocumentStore, scope: Scope, a: AssertionRecord,
                    book: NameBook | None = None) -> list[Want]:
        """一条在用断言想要的边；``book`` 给了就用它认名字（改名、合并时按本事务的数据现建的）。

        名册里认出的实体按 ``store`` 再核一次在不在：回滚了的事务留在进程缓存里的名字不会连出边。
        """
        cur = a.current
        book = book or await self.books.get(scope)
        if is_relation(cur.predicate) or cur.predicate == "works_at":
            return await self._target(store, scope, cur.subject_id, cur.predicate, cur.value,
                                      book)
        if mention_source(cur.predicate):
            # 主语名也算进来：「恒通物流与云帆科技 正在打官司」里两家公司都认（主语自己除外）
            subject = await self._entities.lookup(store, scope, cur.subject_id)
            text = cur.value if subject is None else f"{subject.name} {cur.value}"
            out: list[Want] = []
            for node in book.matcher.find(text, exclude=(cur.subject_id, SELF_ID)):
                if node.startswith("nm_"):
                    out.append((MENTIONS, node, "name"))
                elif await self._entities.lookup(store, scope, node, follow=False) is not None:
                    out.append((MENTIONS, node, "entity"))
            return out
        return []

    async def _target(self, store: DocumentStore, scope: Scope, subject_id: str,
                      predicate: str, value: str, book: NameBook) -> list[Want]:
        """``rel.*`` 与 ``works_at`` 指向哪：实体 id；或任职的名字对到组织实体、否则名字节点。"""
        if value.startswith("ent_"):
            target = await self._entities.lookup(store, scope, value)
            if target is None or target.id == subject_id:
                return []
            return [(predicate, target.id, "entity")]
        if predicate != "works_at" or not normalize(value):
            return []
        org = book.entity(value, kind="organization")
        if org is not None and await self._entities.lookup(store, scope, org,
                                                           follow=False) is not None:
            return [(predicate, org, "entity")]
        return [(predicate, name_node_id(scope.compartment, value), "name")]

    async def matcher(self, store: DocumentStore, scope: Scope) -> NameMatcher:
        """本隔间认得的名字（名册里的匹配器）。"""
        return (await self.books.get(scope)).matcher

    async def name_values(self, store: DocumentStore, scope: Scope) -> list[str]:
        """名字节点的名字（任职写成名字的值）。"""
        return (await self.books.get(scope)).name_values

    async def _supports(self, store: DocumentStore, scope: Scope, ids: Iterable[str],
                        known: Mapping[str, AssertionRecord]) -> list[AssertionRecord]:
        """撑起一条边的断言（在用的）；手里有的不再读。"""
        out: list[AssertionRecord] = []
        for assertion_id in ids:
            rec = known.get(assertion_id)
            if rec is None:
                found = await self._docs.assertion(store, scope, assertion_id)
                rec = None if found is None else found[0]
            if rec is not None and rec.state == "active":
                out.append(rec)
        return out

    async def _add_support(self, uow: UnitOfWork, scope: Scope, a: AssertionRecord,
                           predicate: str, object_id: str, kind: NodeKind) -> None:
        """把断言加到边上；边还没有就建一条并发 ``RelationLinked``。"""
        edge_id = relation_id(a.current.subject_id, predicate, object_id)
        existing = await self.maps.edge(uow.documents, scope, edge_id)
        if existing is not None:
            ids = tuple(dict.fromkeys((*existing.assertion_ids, a.id)))
            await self._refresh(uow, scope, edge_id, {a.id: a}, ids=ids)
            return
        derived = predicate == MENTIONS
        by: EdgeBy = "derived" if derived else _by(scope)
        edge = Edge(id=edge_id, subject_id=a.current.subject_id, predicate=predicate,
                    object_id=object_id, object_kind=kind, assertion_ids=(a.id,), by=by,
                    provenance="inferred" if derived else a.current.provenance,
                    state="active", label=a.current.label)
        await self.maps.put_edge(uow, scope, edge)
        uow.events.append("memory.RelationLinked", RelationLinked(
            relation_id=edge.id, subject_id=edge.subject_id, predicate=predicate,
            object_id=object_id, assertion_id=a.id, by=by).model_dump(mode="json"),
            label=edge.label)
        if kind == "name" and predicate == "works_at":
            # 新的名字节点：先进名册，再给以前随手记里提到过这个名字的断言补上提及边
            await self.books.add(scope, [(a.current.value, object_id)], value=a.current.value)
            await self.reverse(uow, scope, [a.current.value])

    async def _drop_support(self, uow: UnitOfWork, scope: Scope, e: Edge,
                            assertion_id: str, *, every: bool = False) -> None:
        """从边上拿掉一条断言；空了就删边（主人断开过的推演边留着，只是不再有断言）。"""
        ids = tuple(i for i in e.assertion_ids if i != assertion_id)
        if ids or e.state == "suppressed":
            await self._refresh(uow, scope, e.id, {}, ids=ids, dropped=assertion_id,
                                every=every)
            return
        await self.maps.delete_edge(uow, scope, e.id)
        uow.events.append("memory.RelationUnlinked",
                          RelationUnlinked(relation_id=e.id).model_dump(mode="json"),
                          label=e.label)

    async def _refresh(self, uow: UnitOfWork, scope: Scope, edge_id: str,
                       known: Mapping[str, AssertionRecord], *, ids: Sequence[str] | None = None,
                       dropped: str | None = None, every: bool = False) -> None:
        """按撑起的断言重算边的出处与标签后写回。"""
        e = await self.maps.edge(uow.documents, scope, edge_id, every=every)
        if e is None:
            return
        ids = tuple(ids if ids is not None else e.assertion_ids)
        supports = [s for s in await self._supports(uow.documents, scope, ids, known)
                    if s.id != dropped]
        if supports:
            prov = "inferred" if e.by == "derived" else weakest(
                s.current.provenance for s in supports)
            e = replace(e, provenance=prov, label=strictest(s.current.label for s in supports))
        await self.maps.put_edge(uow, scope, replace(e, assertion_ids=ids))

    async def _erase(self, uow: UnitOfWork, scope: Scope, rec: AssertionRecord) -> None:
        """最小删除：边上拿掉它、矛盾里拿掉它、删它的向量与标记（不分隔间）。"""
        for e in await self.maps.edges(uow.documents, scope,
                                       {"subject_id": rec.current.subject_id}, every=True):
            if rec.id in e.assertion_ids:
                await self._drop_support(uow, scope, e, rec.id, every=True)
        await self.contradictions.strip(uow, scope, rec.id)
        if self.dropper is not None and await self.maps.mark(uow.documents, scope,
                                                             rec.id) is not None:
            await self.dropper.drop(uow, scope, rec.id)

    # ---- 实体 ----

    async def entity_named(self, uow: UnitOfWork, scope: Scope, e: EntityRecord) -> None:
        """实体新建、改名、加别名、拆出来之后：以前提到这些名字的断言补上提及边。"""
        if e.id != SELF_ID and not self.erase_only:
            await self.books.add(scope, [(n, e.id) for n in (e.name, *e.aliases)], kind=e.kind)
            await self.reverse(uow, scope, [e.name, *e.aliases])

    async def reverse(self, uow: UnitOfWork, scope: Scope, names: Iterable[str]) -> None:
        """按名字检索断言，只重算提及来源的那些（检索只看已提交的，本事务的另由钩子算）。"""
        index = MemoryIndex(self._storage().index)
        done: set[str] = set()
        for name in names:
            if not eligible_name(name):
                continue
            for hit in await index.search(scope, NS_ASSERTION, normalize(name),
                                          limit=_REVERSE_HITS):
                if hit.id in done:
                    continue
                done.add(hit.id)
                found = await self._docs.assertion(uow.documents, scope, hit.id)
                if found is not None and mention_source(found[0].current.predicate):
                    await self._sync_edges(uow, scope, found[0], found[0])

    async def entities_moved(self, uow: UnitOfWork, scope: Scope,
                             entity_ids: Sequence[str]) -> None:
        """合并、拆开、改名之后：指向这些实体的边按撑起它们的断言重算一遍。"""
        self.books.invalidate(scope)
        if self.erase_only:
            return
        # 进程里的名册是按已提交的数据建的（还是旧名字）：这次重算用本事务里的数据现建一本
        book = await self.books.build(scope, uow.documents)
        for entity_id in entity_ids:
            for e in await self.maps.edges(uow.documents, scope, {"object_id": entity_id}):
                for a in await self._supports(uow.documents, scope, e.assertion_ids, {}):
                    await self._sync_edges(uow, scope, a, a, book)

    async def entity_forgotten(self, uow: UnitOfWork, scope: Scope, entity_id: str) -> None:
        """忘掉实体：以它为主语或客体的边全删（含主人断开过的）。"""
        self.books.invalidate(scope)
        for field in ("subject_id", "object_id"):
            for e in await self.maps.edges(uow.documents, scope, {field: entity_id},
                                           every=True):
                if await self.maps.delete_edge(uow, scope, e.id) and e.state == "active":
                    uow.events.append(
                        "memory.RelationUnlinked",
                        RelationUnlinked(relation_id=e.id).model_dump(mode="json"),
                        label=e.label)
        await self.contradictions.entity_forgotten(uow, scope, entity_id)
