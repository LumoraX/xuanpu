"""关系与矛盾的读（N5 设计稿 5.3「related 的算法」、5.4、5.7 兜底）。

``related``：从种子（实体 id，或文字里认出来的实体与名字节点）按边双向逐跳走，每跳前沿至多 200 个节点；
每走到一个新节点产一条 ``Relation``（主语是种子、谓词是最后一条边的、断言是整条路上的）。投影在时读
``memory.relation``；段关着时从在用的 ``rel.*`` 与值为实体 id 的 ``works_at`` 现算（与假实现同一口径）。
交回前逐条对账本复核：路上任何一条断言已不在用、或不在本隔间，这条不出。
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import TYPE_CHECKING, Any, cast

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.map_docs import MapDocs
from server.contexts.memory.api import Contradiction, Relation
from server.contexts.memory.application._contradiction_sync import ContradictionSync
from server.contexts.memory.domain.contradictions import conflict
from server.contexts.memory.domain.mentions import NameMatcher
from server.contexts.memory.domain.model import SELF_ID
from server.contexts.memory.domain.predicates import is_relation, is_single_valued
from server.contexts.memory.domain.relations import (
    Edge,
    name_node_id,
    relation_id,
    strictest,
    weakest,
)
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from server.contexts.memory.application import Clock, Provider
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.application.projection import MapProjection
    from server.contexts.memory.domain.model import AssertionRecord
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore, Page, Storage

__all__ = ["MAX_FRONTIER", "RelationReader"]

MAX_FRONTIER = 200
"""每跳前沿至多几个节点（超了按撑起的断言数取前 200）。"""

type Neighbors = Callable[[list[str]], Awaitable[list[Edge]]]
type Path = tuple[Edge, ...]


class _ReadCache:
    """一次 ``related`` 里按 id 读过的文档记下来（同一实体、同一断言在多条路上反复出现）。"""

    def __init__(self, store: DocumentStore) -> None:
        """包住一份只读的文档存储。"""
        self._store = store
        self._got: dict[tuple[str, str], Document | None] = {}

    async def get(self, scope: Scope, collection: str, id: str) -> Document | None:  # noqa: A002
        """按 id 读，同一次调用里只读一回。"""
        key = (collection, id)
        if key not in self._got:
            self._got[key] = await self._store.get(scope, collection, id)
        return self._got[key]

    async def query(self, scope: Scope, collection: str, **kw: Any) -> Page[Document]:
        """查询照常转给存储。"""
        return await self._store.query(scope, collection, **kw)


class RelationReader:
    """``related`` 与 ``contradictions`` 的读。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock, entities: Entities,
                 projection: MapProjection | None, max_hops: int = 3) -> None:
        """注入存储、时钟、实体服务、投影（段关着为 None）与最多几跳。"""
        self._storage = storage
        self._entities = entities
        self._projection = projection
        self._max_hops = max_hops
        self._docs = MemoryDocuments()
        self._sync = ContradictionSync(clock=clock, entities=entities, maps=MapDocs())

    # ---- related ----

    async def related(self, scope: Scope, *, entity_id: str | None, text: str | None,
                      hops: int, limit: int) -> list[Relation]:
        """见模块说明。

        Raises:
            ValueError: ``entity_id`` 与 ``text`` 不是恰好给一个，或 ``hops`` 不在 1..上限。
        """
        if (entity_id is None) == (text is None):
            raise ValueError("entity_id 与 text 必须给且只给一个")
        if not 1 <= hops <= min(3, self._max_hops):
            raise ValueError("hops 要在 1..3")
        if limit < 1:
            raise ValueError("limit 至少为 1")
        store = cast("DocumentStore", _ReadCache(self._storage().documents))
        seeds = await self._seeds(store, scope, entity_id, text)
        neighbors = await self._neighbors(store, scope)
        out: list[Relation] = []
        for seed in seeds:
            for hop, path, node in await self._walk(seed, neighbors, hops):
                rel = await self._relation(store, scope, seed, node, hop, path)
                if rel is not None:
                    out.append(rel)
        out.sort(key=lambda r: (r.hops, -len(r.assertion_ids), r.object_id, r.subject_id))
        return out[:limit]

    async def _seeds(self, store: DocumentStore, scope: Scope, entity_id: str | None,
                     text: str | None) -> list[str]:
        """种子：实体 id（顺着合并走），或文字里认出的实体与名字节点。"""
        if entity_id is not None:
            found = await self._entities.lookup(store, scope, entity_id)
            # 边按隔间过滤；实体本身不分隔间地按 id 取（同一实体可以在两个隔间各有断言）
            return [] if found is None else [found.id]
        return (await self._matcher(store, scope)).find(text or "", exclude=(SELF_ID,))

    async def _matcher(self, store: DocumentStore, scope: Scope) -> NameMatcher:
        """认名字用的匹配器：投影在时含名字节点，否则只有实体。"""
        if self._projection is not None:
            return await self._projection.matcher(store, scope)
        rows = await self._docs.all_entities(store, scope, where={"merged_into": None})
        return NameMatcher((n, e.id) for e, _ in rows
                           if e.label.compartment == scope.compartment
                           for n in (e.name, *e.aliases))

    async def _neighbors(self, store: DocumentStore, scope: Scope) -> Neighbors:
        """取邻边的办法：投影在时按节点查边，否则一次现算全部边。"""
        projection = self._projection
        if projection is not None:
            async def projected(nodes: list[str]) -> list[Edge]:
                """以这些节点为任一头的、没被断开的边（经节点文档按 id 取）。"""
                return [e for e in await projection.maps.neighbors(store, scope, nodes)
                        if e.state == "active" and e.assertion_ids]
            return projected
        edges = await self._live_edges(store, scope)

        async def live(nodes: list[str]) -> list[Edge]:
            """现算的边里以这些节点为任一头的。"""
            wanted = set(nodes)
            return [e for e in edges if e.subject_id in wanted or e.object_id in wanted]
        return live

    async def _live_edges(self, store: DocumentStore, scope: Scope) -> list[Edge]:
        """段关着时的边：在用的 ``rel.*`` 与值为实体 id 的 ``works_at``，同一端点对合成一条。"""
        groups: dict[str, list[AssertionRecord]] = defaultdict(list)
        for a, _ in await self._docs.all_assertions(store, scope, where={"state": "active"}):
            cur = a.current
            if cur.label.compartment != scope.compartment or not cur.value.startswith("ent_"):
                continue
            if is_relation(cur.predicate) or cur.predicate == "works_at":
                groups[relation_id(cur.subject_id, cur.predicate, cur.value)].append(a)
        out: list[Edge] = []
        for edge_id, rows in groups.items():
            cur = rows[0].current
            out.append(Edge(
                id=edge_id, subject_id=cur.subject_id, predicate=cur.predicate,
                object_id=cur.value, object_kind="entity",
                assertion_ids=tuple(a.id for a in rows), by="owner",
                provenance=weakest(a.current.provenance for a in rows), state="active",
                label=strictest(a.current.label for a in rows)))
        return out

    async def _walk(self, seed: str, neighbors: Neighbors,
                    hops: int) -> list[tuple[int, Path, str]]:
        """从一个种子广度优先走：每个节点只在最近的一跳出现一次。"""
        seen = {seed}
        frontier: list[tuple[str, Path]] = [(seed, ())]
        out: list[tuple[int, Path, str]] = []
        for hop in range(1, hops + 1):
            edges = await neighbors([node for node, _ in frontier])
            nxt: list[tuple[str, Path]] = []
            for node, path in frontier:
                for e in sorted(edges, key=lambda x: (-len(x.assertion_ids), x.id)):
                    if node not in (e.subject_id, e.object_id):
                        continue
                    other = e.other(node)
                    if other in seen or other == SELF_ID:
                        continue
                    seen.add(other)
                    nxt.append((other, (*path, e)))
            nxt.sort(key=lambda item: -sum(len(e.assertion_ids) for e in item[1]))
            nxt = nxt[:MAX_FRONTIER]
            out.extend((hop, path, node) for node, path in nxt)
            frontier = nxt
            if not frontier:
                break
        return out

    async def _relation(self, store: DocumentStore, scope: Scope, seed: str, node: str,
                        hop: int, path: Path) -> Relation | None:
        """一条路转成 ``Relation``；路上有断言已不在用（兜底复核）就不出。"""
        ids = tuple(dict.fromkeys(i for e in path for i in e.assertion_ids))
        records = [await self._live(store, scope, i) for i in ids]
        if any(r is None for r in records):
            return None
        ent_labels = []
        for e in path:
            for end in (e.subject_id, e.object_id):
                if not end.startswith("ent_"):
                    continue
                found = await self._entities.lookup(store, scope, end)
                # 名册里多出的名字（事务回滚了的实体）认出来的边：实体不在就不出
                if found is None:
                    return None
                # 实体名也给人看、可能进模型：外来导入建的实体，名字的标签算进这条路
                ent_labels.append(Label(scope.compartment, found.label.trust,
                                        found.label.sensitivity))
        last = path[-1]
        prov = weakest(e.provenance for e in path)
        label = strictest([*(e.label for e in path), *ent_labels,
                           *(r.current.label for r in records if r is not None)])
        return Relation(
            subject_id=seed, subject_name=await self.node_name(store, scope, seed, path),
            predicate=last.predicate, object_id=node,
            object_name=await self.node_name(store, scope, node, path),
            assertion_ids=ids, provenance=prov, hops=hop, label=label,
            relation_id=last.id if hop == 1 and self._projection is not None else None)

    async def _live(self, store: DocumentStore, scope: Scope,
                    assertion_id: str) -> AssertionRecord | None:
        """在用、同隔间的断言；否则 None。"""
        found = await self._docs.assertion(store, scope, assertion_id)
        if found is None or found[0].state != "active" \
                or found[0].current.label.compartment != scope.compartment:
            return None
        return found[0]

    async def node_name(self, store: DocumentStore, scope: Scope, node: str,
                        path: Sequence[Edge] = ()) -> str:
        """节点的显示名：实体取名字；名字节点从撑起它的任职断言取值。"""
        if not node.startswith("nm_"):
            found = await self._entities.lookup(store, scope, node, follow=False)
            return node if found is None else found.name
        for e in path:
            for assertion_id in e.assertion_ids:
                rec = await self._live(store, scope, assertion_id)
                if rec is not None and rec.current.predicate == "works_at" \
                        and e.object_id == node:
                    return rec.current.value
        if self._projection is not None:
            for value in await self._projection.name_values(store, scope):
                if name_node_id(scope.compartment, value) == node:
                    return value
        return ""

    # ---- contradictions ----

    async def contradictions(self, scope: Scope, *, subject: str | None,
                             state: str) -> list[Contradiction]:
        """矛盾：只在投影在时有；交回前对账本复核，在开的至少还剩两条在用的。"""
        if state not in ("open", "resolved", "all"):
            raise ValueError("state 只能是 open、resolved、all")
        store = self._storage().documents
        if self._projection is None:
            return [] if state == "resolved" else await self._live_contradictions(
                store, scope, await self._subjects(store, scope, subject))
        where: dict[str, object] = {}
        if state != "all":
            where["state"] = state
        subjects = await self._subjects(store, scope, subject)
        if subjects is not None:
            where["subject_id"] = {"$in": subjects}
        out: list[Contradiction] = []
        for d in await self._projection.maps.contradictions(store, scope, where):
            rows = [r for r in [await self._docs.assertion(store, scope, i)
                                for i in d.assertion_ids] if r is not None]
            if d.state == "open" and sum(r[0].state == "active" for r in rows) < 2:
                continue
            out.append(Contradiction(
                id=d.id, subject_id=d.subject_id, predicate=d.predicate,
                assertion_ids=tuple(r[0].id for r in rows),
                values=tuple(r[0].current.value for r in rows), found_at=d.found_at,
                state=d.state, kept_assertion_id=d.kept_assertion_id, label=d.label,
                subject_name=await self.node_name(store, scope, d.subject_id)))
        out.sort(key=lambda c: (c.found_at, c.id))
        return out

    async def _live_contradictions(self, store: DocumentStore, scope: Scope,
                                   subjects: list[str] | None) -> list[Contradiction]:
        """段关着时现算在开的矛盾（与假实现同一口径；id 由主语与谓词定，没有已了结的）。"""
        groups: dict[tuple[str, str], list[AssertionRecord]] = defaultdict(list)
        for a, _ in await self._docs.all_assertions(store, scope, where={"state": "active"},
                                                    order_by="created_at"):
            cur = a.current
            if is_single_valued(cur.predicate) and cur.label.compartment == scope.compartment \
                    and (subjects is None or cur.subject_id in subjects):
                groups[(cur.subject_id, cur.predicate)].append(a)
        out: list[Contradiction] = []
        for (subject_id, predicate), rows in sorted(groups.items()):
            found = conflict(await self._sync.members(store, scope, rows))
            if found is None:
                continue
            involved = [a for a in rows if a.id in found.assertion_ids]
            digest = hashlib.sha256(f"{subject_id}|{predicate}".encode()).hexdigest()[:24]
            out.append(Contradiction(
                id=f"ctr_{digest}", subject_id=subject_id, predicate=predicate,
                assertion_ids=tuple(a.id for a in involved),
                values=tuple(a.current.value for a in involved),
                found_at=max(a.current.recorded_at for a in involved), state="open",
                kept_assertion_id=None, label=strictest(a.current.label for a in involved),
                subject_name=await self.node_name(store, scope, subject_id)))
        return out

    async def _subjects(self, store: DocumentStore, scope: Scope,
                        subject: str | None) -> list[str] | None:
        """``subject`` 是实体 id 就是它（顺着合并走）；是名字就是同名的实体；没给为 None。"""
        if subject is None:
            return None
        if subject.startswith("ent_"):
            found = await self._entities.lookup(store, scope, subject)
            return [subject] if found is None else [found.id]
        return [e.id for e in await self._entities.exact(store, scope, subject)]
