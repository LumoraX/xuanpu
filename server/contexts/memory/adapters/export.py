"""记忆的 ``Exportable``：导出账本的稳定形状，删干净本线的数据（设计稿第 4 节，ADR 0037 第 7 条）。

导出包里本线写两个文件：

- ``memory/entities.jsonl``：每行一个实体（id、种类、名字、别名、外部引用、事项引用、并进了谁、
  建立时间、标签）；
- ``memory/assertions.jsonl``：每行一条断言（id、状态、是否偏好、导入批、建立时间、当前修订号、
  标签），``revisions`` 是它的全部修订（旧的在前），每次修订带主语、谓词、值、出处、来源种类与
  引用、置信度、有效期、记录时间、适用范围与标签。

撤回句柄、合并搬动清单这些内部账不导出。``erase`` 删掉本线六个集合的全部文档与三个检索命名空间
里对应的条目；先删索引再删文档，中途失败可以重跑。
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
from server.contexts.memory.domain.model import revision_body, stamp
from server.kernel.export import label_row

if TYPE_CHECKING:
    from server.contexts.memory.application import Provider
    from server.contexts.memory.domain.model import AssertionRecord, EntityRecord, Revision
    from server.kernel.export import ExportSink
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

__all__ = ["ERASE_ORDER", "MemoryExportable", "assertion_row", "entity_row", "revision_row"]

_PAGE = 500
"""删除时每页（每个事务）删多少条。"""

ERASE_ORDER: tuple[tuple[str, str | None], ...] = (
    (ENTITIES, NS_ENTITY),
    (ASSERTIONS, NS_ASSERTION),
    (NOTES, NS_NOTE),
    (REVISIONS, None),
    (BATCHES, None),
    (QUOTA, None),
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


class MemoryExportable:
    """记忆账本的导出与删除。"""

    name = "memory"

    def __init__(self, *, storage: Provider[Storage]) -> None:
        """注入存储（延迟取）。"""
        self._storage = storage
        self._docs = MemoryDocuments()

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """写 ``memory/entities`` 与 ``memory/assertions`` 两个 JSONL。"""
        store = self._storage().documents
        entities = await self._docs.all_entities(store, scope, order_by="created_at")
        sink.write_jsonl(f"{self.name}/entities", [entity_row(e) for e, _ in entities])
        rows: list[dict[str, Any]] = []
        for a, _ in await self._docs.all_assertions(store, scope, order_by="created_at"):
            rows.append(assertion_row(a, await self._docs.revisions_of(store, scope, a.id)))
        sink.write_jsonl(f"{self.name}/assertions", rows)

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
