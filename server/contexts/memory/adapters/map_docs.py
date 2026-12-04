"""关系版图四个集合的读写（N5 设计稿 5.2）：边、矛盾、向量标记、索引状态。

写只经调用方给的事务（与 ``MemoryDocuments`` 同一约定），读收任一 ``DocumentStore``。文档 body 只放
id、谓词名、状态与时间，不放名字与值（忘掉之后投影里不留内容）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— dataclass 字段
from typing import TYPE_CHECKING, Any, Literal, cast

from server.contexts.memory.domain.model import stamp, unstamp
from server.contexts.memory.domain.relations import Edge
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.contexts.memory.api import Provenance
    from server.contexts.memory.domain.relations import EdgeBy, NodeKind
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore, UnitOfWork

__all__ = ["CONTRADICTIONS", "MAP_COLLECTIONS", "RELATIONS", "VECTOR_MARKS", "VECTOR_STATE",
           "ContradictionDoc", "MapDocs", "VectorMark", "VectorState"]

RELATIONS = "memory.relation"
CONTRADICTIONS = "memory.contradiction"
VECTOR_MARKS = "memory.vector_mark"
VECTOR_STATE = "memory.vector_state"
RELATION_NODES = "memory.relation_node"
"""每个节点一份：以它为一头的边 id（按 id 取，邻边不用扫全表）。"""
MAP_COLLECTIONS = (RELATIONS, RELATION_NODES, CONTRADICTIONS, VECTOR_MARKS, VECTOR_STATE)
STATE_ID = "assertion"
"""索引状态文档的 id（命名空间 ``memory.assertion`` 一份）。"""

IndexStatus = Literal["building", "ready", "unavailable", "budget", "full"]


@dataclass(frozen=True)
class ContradictionDoc:
    """一处矛盾（文档 ``memory.contradiction``）；值不存，读时从断言现取。"""

    id: str
    subject_id: str
    predicate: str
    assertion_ids: tuple[str, ...]
    state: Literal["open", "resolved"]
    kept_assertion_id: str | None
    dismissed_values: str | None
    found_at: datetime
    resolved_at: datetime | None
    label: Label


@dataclass(frozen=True)
class VectorMark:
    """一条断言的向量标记（文档 ``memory.vector_mark``，id 是断言 id）。"""

    id: str
    revision_id: str
    text_sha: str
    model: str | None
    state: Literal["dirty", "indexed"]
    subject_id: str
    label: Label


@dataclass(frozen=True)
class VectorState:
    """一位主人语义索引的状态（文档 ``memory.vector_state``）。"""

    model: str | None
    status: IndexStatus
    eligible: int
    indexed: int
    cursor: str | None
    last_error: str | None
    updated_at: datetime


def _edge_body(e: Edge) -> dict[str, Any]:
    """边转 body。"""
    return {"subject_id": e.subject_id, "predicate": e.predicate, "object_id": e.object_id,
            "object_kind": e.object_kind, "assertion_ids": list(e.assertion_ids), "by": e.by,
            "provenance": e.provenance, "state": e.state}


def _edge_from(doc: Document) -> Edge:
    """从文档读回边。"""
    b = doc.body
    return Edge(id=doc.id, subject_id=b["subject_id"], predicate=b["predicate"],
                object_id=b["object_id"], object_kind=cast("NodeKind", b["object_kind"]),
                assertion_ids=tuple(b["assertion_ids"]), by=cast("EdgeBy", b["by"]),
                provenance=cast("Provenance", b["provenance"]),
                state=cast("Literal['active', 'suppressed']", b["state"]), label=doc.label)


def _ctr_body(c: ContradictionDoc) -> dict[str, Any]:
    """矛盾转 body。"""
    return {"subject_id": c.subject_id, "predicate": c.predicate,
            "assertion_ids": list(c.assertion_ids), "state": c.state,
            "kept_assertion_id": c.kept_assertion_id, "dismissed_values": c.dismissed_values,
            "found_at": stamp(c.found_at),
            "resolved_at": None if c.resolved_at is None else stamp(c.resolved_at)}


def _ctr_from(doc: Document) -> ContradictionDoc:
    """从文档读回矛盾。"""
    b = doc.body
    resolved = b["resolved_at"]
    return ContradictionDoc(
        id=doc.id, subject_id=b["subject_id"], predicate=b["predicate"],
        assertion_ids=tuple(b["assertion_ids"]),
        state=cast("Literal['open', 'resolved']", b["state"]),
        kept_assertion_id=b["kept_assertion_id"], dismissed_values=b["dismissed_values"],
        found_at=unstamp(b["found_at"]), resolved_at=None if resolved is None else unstamp(resolved),
        label=doc.label)


def _mark_from(doc: Document) -> VectorMark:
    """从文档读回向量标记。"""
    b = doc.body
    return VectorMark(id=doc.id, revision_id=b["revision_id"], text_sha=b["text_sha"],
                      model=b["model"], state=cast("Literal['dirty', 'indexed']", b["state"]),
                      subject_id=b["subject_id"], label=doc.label)


class MapDocs:
    """四个集合的读写；``page_size`` 是读全部时每页取多少条。"""

    def __init__(self, *, page_size: int = 1000) -> None:
        """记下翻页大小（存储一页一次扫描，边多时页大些少扫几遍）。"""
        self._page = page_size

    async def _all(self, store: DocumentStore, scope: Scope, collection: str, *,
                   where: Mapping[str, Any] | None = None,
                   every: bool = False) -> list[Document]:
        """按条件查出全部：只留与作用域同一隔间的；``every`` 为真时不分隔间（删除路径用）。"""
        out: list[Document] = []
        after: str | None = None
        while True:
            page = await store.query(scope, collection, where=where, limit=self._page,
                                     after=after)
            out.extend(d for d in page.items
                       if every or d.label.compartment == scope.compartment)
            if page.next_after is None:
                return out
            after = page.next_after

    async def _put(self, uow: UnitOfWork, scope: Scope, collection: str, id: str,  # noqa: A002
                   body: dict[str, Any], label: Label) -> None:
        """新建或改写（按现有版本）。"""
        cur = await uow.documents.get(scope, collection, id)
        await uow.documents.put(scope, collection, id, body, label=label,
                                expected_version=None if cur is None else cur.version)

    async def _delete(self, uow: UnitOfWork, scope: Scope, collection: str,
                      id: str) -> bool:  # noqa: A002
        """删一条；没有交回假。"""
        cur = await uow.documents.get(scope, collection, id)
        if cur is None:
            return False
        await uow.documents.delete(scope, collection, id, expected_version=cur.version)
        return True

    # ---- 边 ----

    async def edge(self, store: DocumentStore, scope: Scope, edge_id: str, *,
                   every: bool = False) -> Edge | None:
        """按 id 读一条边（别的隔间的当作没有；``every`` 为真时不分隔间）。"""
        doc = await store.get(scope, RELATIONS, edge_id)
        if doc is None or (not every and doc.label.compartment != scope.compartment):
            return None
        return _edge_from(doc)

    async def edges(self, store: DocumentStore, scope: Scope,
                    where: Mapping[str, Any], *, every: bool = False) -> list[Edge]:
        """按条件查边（``every`` 为真时不分隔间）。"""
        return [_edge_from(d) for d in await self._all(store, scope, RELATIONS, where=where,
                                                       every=every)]

    async def put_edge(self, uow: UnitOfWork, scope: Scope, e: Edge) -> None:
        """写一条边；新边记进两头的节点文档。"""
        is_new = await uow.documents.get(scope, RELATIONS, e.id) is None
        await self._put(uow, scope, RELATIONS, e.id, _edge_body(e), e.label)
        if is_new:
            for node in (e.subject_id, e.object_id):
                await self._node(uow, scope, node, add=e.id)

    async def delete_edge(self, uow: UnitOfWork, scope: Scope, edge_id: str) -> bool:
        """删一条边，并从两头的节点文档里拿掉。"""
        doc = await uow.documents.get(scope, RELATIONS, edge_id)
        if doc is None:
            return False
        await uow.documents.delete(scope, RELATIONS, edge_id, expected_version=doc.version)
        for node in (doc.body["subject_id"], doc.body["object_id"]):
            await self._node(uow, scope, node, remove=edge_id)
        return True

    async def _node(self, uow: UnitOfWork, scope: Scope, node: str, *, add: str | None = None,
                    remove: str | None = None) -> None:
        """改一个节点文档的边 id 列表；空了删掉。"""
        cur = await uow.documents.get(scope, RELATION_NODES, node)
        ids = [] if cur is None else list(cur.body["edge_ids"])
        if add is not None and add not in ids:
            ids.append(add)
        if remove is not None and remove in ids:
            ids.remove(remove)
        if not ids:
            if cur is not None:
                await uow.documents.delete(scope, RELATION_NODES, node,
                                           expected_version=cur.version)
            return
        await uow.documents.put(scope, RELATION_NODES, node, {"edge_ids": ids},
                                label=Label(scope.compartment, "owner"),
                                expected_version=None if cur is None else cur.version)

    async def neighbors(self, store: DocumentStore, scope: Scope,
                        nodes: Sequence[str]) -> list[Edge]:
        """以这些节点为一头的边（按节点文档逐条按 id 取，只留本隔间的）。"""
        out: dict[str, Edge] = {}
        for node in nodes:
            doc = await store.get(scope, RELATION_NODES, node)
            for edge_id in [] if doc is None else doc.body["edge_ids"]:
                if edge_id not in out:
                    e = await self.edge(store, scope, edge_id)
                    if e is not None:
                        out[edge_id] = e
        return list(out.values())

    # ---- 矛盾 ----

    async def contradiction(self, store: DocumentStore, scope: Scope,
                            ctr_id: str) -> ContradictionDoc | None:
        """按 id 读一处矛盾（别的隔间的当作没有）。"""
        doc = await store.get(scope, CONTRADICTIONS, ctr_id)
        if doc is None or doc.label.compartment != scope.compartment:
            return None
        return _ctr_from(doc)

    async def contradictions(self, store: DocumentStore, scope: Scope,
                             where: Mapping[str, Any] | None = None, *,
                             every: bool = False) -> list[ContradictionDoc]:
        """按条件查矛盾（``every`` 为真时不分隔间）。"""
        return [_ctr_from(d) for d in await self._all(store, scope, CONTRADICTIONS, where=where,
                                                      every=every)]

    async def put_contradiction(self, uow: UnitOfWork, scope: Scope,
                                c: ContradictionDoc) -> None:
        """写一处矛盾。"""
        await self._put(uow, scope, CONTRADICTIONS, c.id, _ctr_body(c), c.label)

    async def delete_contradiction(self, uow: UnitOfWork, scope: Scope, ctr_id: str) -> bool:
        """删一处矛盾。"""
        return await self._delete(uow, scope, CONTRADICTIONS, ctr_id)

    # ---- 向量标记与状态 ----

    async def mark(self, store: DocumentStore, scope: Scope,
                   assertion_id: str) -> VectorMark | None:
        """读一条向量标记。"""
        doc = await store.get(scope, VECTOR_MARKS, assertion_id)
        return None if doc is None else _mark_from(doc)

    async def marks(self, store: DocumentStore, scope: Scope, *,
                    where: Mapping[str, Any] | None = None, limit: int = 64,
                    after: str | None = None) -> tuple[list[VectorMark], str | None]:
        """按条件查一页向量标记。"""
        page = await store.query(scope, VECTOR_MARKS, where=where, limit=limit, after=after)
        return [_mark_from(d) for d in page.items], page.next_after

    async def mark_versioned(self, store: DocumentStore, scope: Scope,
                             assertion_id: str) -> tuple[VectorMark, int] | None:
        """读一条向量标记与它的文档版本（乐观锁用）。"""
        doc = await store.get(scope, VECTOR_MARKS, assertion_id)
        return None if doc is None else (_mark_from(doc), doc.version)

    async def put_mark(self, uow: UnitOfWork, scope: Scope, m: VectorMark, *,
                       expected_version: int | None = None) -> None:
        """写一条向量标记；给了 ``expected_version`` 就按它改（被删或被改过抛 ``VersionConflict``）。"""
        body = {"revision_id": m.revision_id, "text_sha": m.text_sha, "model": m.model,
                "state": m.state, "subject_id": m.subject_id}
        if expected_version is None:
            await self._put(uow, scope, VECTOR_MARKS, m.id, body, m.label)
            return
        await uow.documents.put(scope, VECTOR_MARKS, m.id, body, label=m.label,
                                expected_version=expected_version)

    async def delete_mark(self, uow: UnitOfWork, scope: Scope, assertion_id: str) -> bool:
        """删一条向量标记。"""
        return await self._delete(uow, scope, VECTOR_MARKS, assertion_id)

    async def state(self, store: DocumentStore, scope: Scope) -> VectorState | None:
        """读索引状态；还没建过为 None。"""
        doc = await store.get(scope, VECTOR_STATE, STATE_ID)
        if doc is None:
            return None
        b = doc.body
        return VectorState(model=b["model"], status=cast("IndexStatus", b["status"]),
                           eligible=int(b["eligible"]), indexed=int(b["indexed"]),
                           cursor=b["cursor"], last_error=b["last_error"],
                           updated_at=unstamp(b["updated_at"]))

    async def put_state(self, uow: UnitOfWork, scope: Scope, s: VectorState,
                        label: Label) -> None:
        """写索引状态。"""
        await self._put(uow, scope, VECTOR_STATE, STATE_ID, {
            "model": s.model, "status": s.status, "eligible": s.eligible,
            "indexed": s.indexed, "cursor": s.cursor, "last_error": s.last_error,
            "updated_at": stamp(s.updated_at)}, label)
