"""记忆的 ``Exportable``：导出账本的稳定形状，删干净本线的数据（设计稿第 4 节，ADR 0037 第 7 条）。

导出包里本线写两个文件：

- ``memory/entities.jsonl``：每行一个实体（id、种类、名字、别名、外部引用、事项引用、并进了谁、
  建立时间、标签）；
- ``memory/assertions.jsonl``：每行一条断言（id、状态、是否偏好、导入批、建立时间、当前修订号、
  标签），``revisions`` 是它的全部修订（旧的在前），每次修订带主语、谓词、值、出处、来源种类与
  引用、置信度、有效期、记录时间、适用范围与标签；
- ``memory/notes.jsonl``：每行一块导入的笔记（id、文件 id、文件名、第几块、正文、导入批、建立时间）；
- ``memory/imports.jsonl``：每行一批导入（id、种类、文件 id 或来源 id、建了哪些实体、断言、笔记、
  建立时间）。

第二版 ``relation_map`` 段开着时另写两个文件（N5 设计稿 5.7）：

- ``memory/relations.jsonl``：主人或管家连的边，与主人断开过的推演边（主人做过的决定）；
- ``memory/contradictions.jsonl``：每处矛盾的 id、主语、谓词、断言 id、状态、留了哪条、发现与了结时间、标签。

推演出来的边、向量、向量标记与索引状态不导出：都能由账本重建，向量离了所用的模型也没有用处。

撤回句柄、合并搬动清单、配额计数这些内部账不导出。``erase`` 删掉本线六个集合（与关系版图的四个集合，段关着也删：开过又关的
主人照样删干净）的全部文档与三个检索命名空间里对应的条目；先删索引再删文档，中途失败可以重跑。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.memory.adapters.documents import (
    ASSERTIONS,
    BATCHES,
    ENTITIES,
    NOTES,
    QUOTA,
    REVISIONS,
    MemoryDocuments,
)
from server.contexts.memory.adapters.index import NS_ASSERTION, NS_ENTITY, NS_NOTE
from server.contexts.memory.adapters.map_docs import MAP_COLLECTIONS, MapDocs
from server.contexts.memory.domain.model import revision_body, stamp
from server.kernel.export import label_row

if TYPE_CHECKING:
    from server.contexts.memory.adapters.documents import ImportBatch, Note
    from server.contexts.memory.application import Provider
    from server.contexts.memory.domain.model import AssertionRecord, EntityRecord, Revision
    from server.kernel.export import ExportSink
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

__all__ = ["ERASE_ORDER", "MemoryExportable", "assertion_row", "batch_row", "entity_row",
           "note_row", "revision_row"]

_PAGE = 500
"""删除时每页（每个事务）删多少条。"""

ERASE_ORDER: tuple[tuple[str, str | None], ...] = (
    (ENTITIES, NS_ENTITY),
    (ASSERTIONS, NS_ASSERTION),
    (NOTES, NS_NOTE),
    (REVISIONS, None),
    (BATCHES, None),
    (QUOTA, None),
    *((c, None) for c in MAP_COLLECTIONS),
)
"""要删的集合与它对应的检索命名空间（没有索引的为 None）。"""


def entity_row(e: EntityRecord) -> dict[str, Any]:
    """一个实体导出成一行。"""
    return {"id": e.id, "kind": e.kind, "name": e.name, "aliases": list(e.aliases),
            "external_refs": list(e.external_refs), "matter_ref": e.matter_ref,
            "merged_into": e.merged_into, "created_at": stamp(e.created_at),
            "label": label_row(e.label)}


def revision_row(r: Revision) -> dict[str, Any]:
    """一次修订导出成一个对象。"""
    return {"id": r.id, **revision_body(r), "label": label_row(r.label)}


def assertion_row(a: AssertionRecord, revisions: list[Revision]) -> dict[str, Any]:
    """一条断言连同它的全部修订导出成一行。"""
    return {"id": a.id, "state": a.state, "is_preference": a.is_preference,
            "batch_id": a.batch_id, "created_at": stamp(a.created_at),
            "current_revision_id": a.current.id, "label": label_row(a.current.label),
            "revisions": [revision_row(r) for r in revisions]}


def note_row(n: Note) -> dict[str, Any]:
    """一块笔记导出成一行。"""
    return {"id": n.id, "file_id": n.file_id, "name": n.name, "index": n.index, "text": n.text,
            "batch_id": n.batch_id, "created_at": stamp(n.created_at)}


def batch_row(b: ImportBatch) -> dict[str, Any]:
    """一批导入导出成一行（不含撤回句柄）。"""
    return {"id": b.id, "kind": b.kind, "file_id": b.file_id, "source_id": b.source_id,
            "entity_ids": list(b.entity_ids), "assertion_ids": list(b.assertion_ids),
            "note_ids": list(b.note_ids), "created_at": stamp(b.created_at)}


class MemoryExportable:
    """记忆账本的导出与删除。"""

    name = "memory"

    def __init__(self, *, storage: Provider[Storage], relation_map: bool = False) -> None:
        """注入存储（延迟取）；``relation_map`` 为真时导出关系与矛盾两个文件。"""
        self._storage = storage
        self._docs = MemoryDocuments()
        self._relation_map = relation_map

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """写 ``memory/entities``、``memory/assertions``、``memory/notes``、``memory/imports`` 四个 JSONL。"""
        store = self._storage().documents
        entities = await self._docs.all_entities(store, scope, order_by="created_at")
        sink.write_jsonl(f"{self.name}/entities", [entity_row(e) for e, _ in entities])
        rows: list[dict[str, Any]] = []
        for a, _ in await self._docs.all_assertions(store, scope, order_by="created_at"):
            rows.append(assertion_row(a, await self._docs.revisions_of(store, scope, a.id)))
        sink.write_jsonl(f"{self.name}/assertions", rows)
        sink.write_jsonl(f"{self.name}/notes",
                         [note_row(n) for n in await self._docs.all_notes(store, scope)])
        sink.write_jsonl(f"{self.name}/imports",
                         [batch_row(b) for b in await self._docs.all_batches(store, scope)])
        if self._relation_map:
            await self._export_map(scope, sink)

    async def _export_map(self, scope: Scope, sink: ExportSink) -> None:
        """关系（主人与管家连的、主人断开过的推演边）与矛盾。"""
        maps, store = MapDocs(), self._storage().documents
        edges = [e for e in await maps.edges(store, scope, {})
                 if e.by != "derived" or e.state == "suppressed"]
        sink.write_jsonl(f"{self.name}/relations", [{
            "id": e.id, "subject_id": e.subject_id, "predicate": e.predicate,
            "object_id": e.object_id, "object_kind": e.object_kind,
            "assertion_ids": list(e.assertion_ids), "by": e.by, "provenance": e.provenance,
            "state": e.state, "label": label_row(e.label)} for e in edges])
        sink.write_jsonl(f"{self.name}/contradictions", [{
            "id": c.id, "subject_id": c.subject_id, "predicate": c.predicate,
            "assertion_ids": list(c.assertion_ids), "state": c.state,
            "kept_assertion_id": c.kept_assertion_id, "found_at": stamp(c.found_at),
            "resolved_at": None if c.resolved_at is None else stamp(c.resolved_at),
            "label": label_row(c.label)} for c in await maps.contradictions(store, scope)])

    async def erase(self, scope: Scope) -> None:
        """删干净本线六个集合与三个检索命名空间；可以重跑。"""
        for collection, namespace in ERASE_ORDER:
            await self._erase_collection(scope, collection, namespace)

    async def _erase_collection(self, scope: Scope, collection: str,
                                namespace: str | None) -> None:
        """一页一个事务地删一个集合（先删这页文档的索引条目），直到删空。"""
        storage = self._storage()
        while True:
            page = await storage.documents.query(scope, collection, limit=_PAGE)
            if not page.items:
                return
            if namespace is not None:
                for doc in page.items:
                    await storage.index.remove(scope, namespace, doc.id)
            async with storage.unit_of_work(scope) as uow:
                for doc in page.items:
                    await uow.documents.delete(scope, collection, doc.id,
                                               expected_version=doc.version)
