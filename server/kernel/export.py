"""导出、注销与旧数据的端口（规范第 7.5 节；各线实现，L1 编排）。

导出包格式：``manifest.json`` + ``events.jsonl`` + ``<name>/*.jsonl`` + ``files/``。``ExportSink`` 负责
把路径落到包里（``write_jsonl("events", …)`` → ``events.jsonl``，``write_jsonl("agenda/todo", …)`` →
``agenda/todo.jsonl``，``write_file(p, …)`` → ``files/<p>``），收尾时写 ``manifest.json``。

通用文档存储与事件日志由本模块的 ``DocumentExportable`` 一并导出与删除，只存文档的线不用另写：

- 导出：每个集合一个 ``documents/<集合>.jsonl``，事件进 ``events.jsonl``，对象的元数据进
  ``documents/_blobs.jsonl``、字节进 ``files/documents/<key>``；全文索引是派生数据，不导出；
- 删除：对象、索引条目、文档、事件（连同序号）都删干净；可以重跑。

存储得另外提供 ``OwnerInventory``（列出一位主人有哪些集合、索引条目与对象，并清掉事件）：这是
导出与注销专用的内核接口，三份存储都实现，不给业务代码用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from server.kernel.scope import OwnerId  # noqa: TC001 —— get_type_hints 运行时解析
from server.kernel.storage.ports import NotFound

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import EventReader
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, OwnerInventory, Storage

_PAGE = 500
"""翻页读文档与事件时每页多少条。"""

BLOBS_NAME = "_blobs"
"""对象元数据在导出包里的文件名（``documents/_blobs.jsonl``）；集合不能叫这个名字。"""


class ExportSink(Protocol):
    """导出包的写入端。"""

    def write_jsonl(self, name: str, rows: Iterable[dict[str, Any]]) -> None:
        """写一个 ``<name>.jsonl``；同名只能写一次。"""
        ...

    def write_file(self, path: str, data: bytes) -> None:
        """写一个 ``files/<path>``；同名只能写一次。"""
        ...


class Exportable(Protocol):
    """一条线的数据：能导出、能删干净。"""

    name: str
    """``agenda``、``memory``……导出包里本线的目录名。"""

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """写 JSONL 与文件。"""
        ...

    async def erase(self, scope: Scope) -> None:
        """删干净本线的全部数据。"""
        ...


@dataclass(frozen=True)
class LegacyLink:
    """主人与旧的「租户 → 员工」的对应。"""

    owner_id: OwnerId
    tenant_id: str
    user_id: str


@dataclass(frozen=True)
class ImportReport:
    """一次旧数据导入的结果。"""

    imported: int
    skipped: int
    notes: tuple[str, ...]


class LegacyImportable(Protocol):
    """把旧的「租户 → 员工」数据搬进主人名下；各线按需实现。"""

    name: str

    async def import_legacy(self, scope: Scope, link: LegacyLink) -> ImportReport:
        """搬一位员工的旧数据。"""
        ...

    async def erase_legacy(self, link: LegacyLink) -> None:
        """删掉这位员工的旧数据。"""
        ...


def label_row(label: Label) -> dict[str, Any]:
    """标签导出成 JSON 对象。"""
    return {"compartment": {"kind": label.compartment.kind,
                            "realm_id": label.compartment.realm_id},
            "trust": label.trust, "sensitivity": label.sensitivity}


def document_row(doc: Document) -> dict[str, Any]:
    """一条文档导出成一行。"""
    return {"collection": doc.collection, "id": doc.id, "version": doc.version,
            "body": doc.body, "label": label_row(doc.label),
            "updated_at": doc.updated_at.isoformat()}


def event_row(event: EventEnvelope) -> dict[str, Any]:
    """一条事件导出成一行。"""
    return {"event_id": event.event_id, "seq": event.seq, "type": event.type,
            "actor": {"kind": event.actor.kind, "id": event.actor.id},
            "label": label_row(event.label), "at": event.at.isoformat(),
            "commission_id": event.commission_id, "causation_id": event.causation_id,
            "payload": event.payload}


class DocumentExportable:
    """通用文档存储与事件日志的 ``Exportable``：三份存储都能用。"""

    name = "documents"

    def __init__(self, storage: Storage, *, events: EventReader,
                 inventory: OwnerInventory) -> None:
        """存储、事件读取与清单（三份存储都同时实现这三样，传同一个对象即可）。"""
        self._storage = storage
        self._events = events
        self._inventory = inventory

    async def _documents(self, scope: Scope, collection: str) -> list[Document]:
        """一个集合的全部文档，按 id 升序。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(scope, collection, limit=_PAGE,
                                                       after=after)
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    async def _all_events(self, scope: Scope) -> list[EventEnvelope]:
        """这位主人的全部事件，按 seq 升序。"""
        events: list[EventEnvelope] = []
        while True:
            batch = await self._events.read(scope, after_seq=events[-1].seq if events else 0,
                                            limit=_PAGE)
            events.extend(batch)
            if len(batch) < _PAGE:
                return events

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """每个集合一个 JSONL，事件一个 JSONL，对象写元数据与字节。"""
        for collection in await self._inventory.collections(scope):
            if collection == BLOBS_NAME:
                raise ValueError(f"集合名 {BLOBS_NAME!r} 与导出包里的对象清单重名")
            rows = [document_row(d) for d in await self._documents(scope, collection)]
            sink.write_jsonl(f"{self.name}/{collection}", rows)
        sink.write_jsonl("events", [event_row(e) for e in await self._all_events(scope)])
        blob_rows: list[dict[str, Any]] = []
        for stored in await self._inventory.stored_blobs(scope):
            path = f"{self.name}/{stored.ref.key}"
            sink.write_file(path, await self._storage.blobs.get(scope, stored.ref))
            blob_rows.append({"key": stored.ref.key, "size": stored.ref.size,
                              "content_type": stored.ref.content_type,
                              "label": label_row(stored.label), "file": f"files/{path}"})
        sink.write_jsonl(f"{self.name}/{BLOBS_NAME}", blob_rows)

    async def erase(self, scope: Scope) -> None:
        """依次删对象、索引、文档、事件；中途失败可以重跑。"""
        for stored in await self._inventory.stored_blobs(scope):
            try:
                await self._storage.blobs.delete(scope, stored.ref)
            except NotFound:
                continue  # 列清单之后被并发删掉了：要的结果已经达成
        for namespace, entry_id in await self._inventory.index_entries(scope):
            await self._storage.index.remove(scope, namespace, entry_id)
        for collection in await self._inventory.collections(scope):
            await self._erase_collection(scope, collection)
        await self._inventory.erase_events(scope)

    async def _erase_collection(self, scope: Scope, collection: str) -> None:
        """一页一个事务地删一个集合，直到删空。"""
        while True:
            page = await self._storage.documents.query(scope, collection, limit=_PAGE)
            if not page.items:
                return
            async with self._storage.unit_of_work(scope) as uow:
                for doc in page.items:
                    await uow.documents.delete(scope, collection, doc.id,
                                               expected_version=doc.version)
