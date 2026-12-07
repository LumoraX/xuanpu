"""按主人、按插件命名空间隔离的数据存储与 ``PluginDataExportable``（M2）。

插件数据存入核心文档集合 ``plugins.data``，文档键为 ``<plugin_id>:<key>``，通过 ``Storage``
强制按 ``owner_id`` 隔离，并按 ``plugin_id`` 做命名空间隔离。
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import TYPE_CHECKING, Any, Protocol

from ulid import ULID

from server.kernel.export import document_row
from server.kernel.plugins.host_v3.registry import (
    DATA_COLLECTION,
    INSTALLED_COLLECTION,
    OwnerPluginRegistry,
)
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.export import ExportSink
    from server.kernel.scope import OwnerId, Scope
    from server.kernel.storage.ports import Document, Storage

_PAGE_LIMIT = 200
_ZIP_FIXED_TIME = (2020, 1, 1, 0, 0, 0)


class PluginExportArchiver(Protocol):
    """卸载时 ``data_action="export"`` 把插件数据 zip 存入主人资料库或对象存储的端口。"""

    async def store_export(
        self, scope: Scope, name: str, data: bytes, content_type: str, *, label: Label
    ) -> str:
        """存一份插件导出 zip，返回可读的导出件引用。"""
        ...


class OwnerWorkerStopper(Protocol):
    """停掉某位主人或单个插件活跃沙盒 worker 的回调协议。"""

    async def stop_plugin(self, owner_id: OwnerId, plugin_id: str) -> None:
        """停止指定主人的某个插件 worker。"""
        ...

    async def stop_owner(self, owner_id: OwnerId) -> None:
        """停止指定主人名下的全部活跃 worker。"""
        ...


class BlobExportArchiver:
    """默认插件导出归档器：写入核心 ``BlobStore`` 并交回 ``exp_<ULID>`` 引用。"""

    def __init__(self, storage: Storage) -> None:
        """注入核心存储端口。"""
        self._storage = storage

    async def store_export(
        self, scope: Scope, name: str, data: bytes, content_type: str, *, label: Label
    ) -> str:
        """将导出 zip 存入 ``BlobStore``，返回导出件标识。"""
        export_id = f"exp_{ULID()}"
        key = f"plugins/exports/{export_id}/{name}"
        await self._storage.blobs.put(scope, key, data, content_type=content_type, label=label)
        return export_id


def _doc_id(plugin_id: str, key: str) -> str:
    """拼出插件命名空间数据文档 id。"""
    return f"{plugin_id}:{key}"


class ScopedPluginDataStore:
    """按 ``(owner_id, plugin_id)`` 双重隔离的插件数据存储。"""

    def __init__(self, storage: Storage) -> None:
        """注入核心存储端口。"""
        self._storage = storage

    async def put(self, scope: Scope, plugin_id: str, key: str, value: Any) -> None:
        """向本主人指定插件的命名空间写入单条键值。"""
        await self.put_many(scope, plugin_id, {key: value})

    async def put_many(self, scope: Scope, plugin_id: str, items: Mapping[str, Any]) -> None:
        """向本主人指定插件的命名空间批量写入键值。"""
        if not items:
            return
        label = Label(scope.compartment, "owner")
        async with self._storage.unit_of_work(scope) as uow:
            for key, value in items.items():
                doc_id = _doc_id(plugin_id, key)
                existing = await uow.documents.get(scope, DATA_COLLECTION, doc_id)
                body = {"plugin_id": plugin_id, "key": key, "value": value}
                await uow.documents.put(
                    scope,
                    DATA_COLLECTION,
                    doc_id,
                    body,
                    label=label,
                    expected_version=None if existing is None else existing.version,
                )

    async def read_all(self, scope: Scope, plugin_id: str) -> dict[str, Any]:
        """读取本主人指定插件命名空间的全部键值。"""
        docs = await self._list_docs(scope, plugin_id)
        return {str(doc.body["key"]): doc.body["value"] for doc in docs}

    async def delete_all(self, scope: Scope, plugin_id: str) -> int:
        """物理删除本主人指定插件命名空间的全部记录，返回删除条数。"""
        docs = await self._list_docs(scope, plugin_id)
        if not docs:
            return 0
        async with self._storage.unit_of_work(scope) as uow:
            for doc in docs:
                await uow.documents.delete(
                    scope, DATA_COLLECTION, doc.id, expected_version=doc.version
                )
        return len(docs)

    async def export_zip(self, scope: Scope, plugin_id: str) -> tuple[bytes, int]:
        """将插件命名空间数据打包为 ``data.jsonl`` + ``manifest.json`` 的 zip 字节。"""
        docs = await self._list_docs(scope, plugin_id)
        rows = [
            json.dumps(
                {"key": str(doc.body["key"]), "value": doc.body["value"]},
                sort_keys=True,
                ensure_ascii=False,
            )
            for doc in sorted(docs, key=lambda item: str(item.body["key"]))
        ]
        manifest = json.dumps(
            {"plugin_id": plugin_id, "owner_id": str(scope.owner_id), "items": len(rows)},
            sort_keys=True,
            ensure_ascii=False,
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for filename, text in (("manifest.json", manifest), ("data.jsonl", "\n".join(rows))):
                info = zipfile.ZipInfo(filename, date_time=_ZIP_FIXED_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, text.encode("utf-8"))
        return buf.getvalue(), len(rows)

    async def _list_docs(self, scope: Scope, plugin_id: str) -> list[Document]:
        """翻页查出本主人指定插件的全部数据文档。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope,
                DATA_COLLECTION,
                where={"plugin_id": plugin_id},
                limit=_PAGE_LIMIT,
                after=after,
            )
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after


class PluginDataExportable:
    """导出与注销本主人的全部已装插件、命名空间数据与活跃 worker（实现 ``Exportable``）。"""

    name = "plugins"

    def __init__(
        self, storage: Storage, *, stopper: OwnerWorkerStopper | None = None
    ) -> None:
        """注入核心存储与可选的 worker 停止器。"""
        self._storage = storage
        self._registry = OwnerPluginRegistry(storage)
        self._stopper = stopper

    async def _query_all(self, scope: Scope, collection: str) -> list[Document]:
        """翻页读出本主人一个集合的全部文档。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope, collection, limit=_PAGE_LIMIT, after=after
            )
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """导出本主人的已装插件清单与命名空间数据。"""
        installed = await self._query_all(scope, INSTALLED_COLLECTION)
        data = await self._query_all(scope, DATA_COLLECTION)
        sink.write_jsonl(f"{self.name}/installed", [document_row(doc) for doc in installed])
        sink.write_jsonl(f"{self.name}/data", [document_row(doc) for doc in data])

    async def erase(self, scope: Scope) -> None:
        """注销主人时先停掉名下全部活跃沙盒 worker，再删净归档对象与文档。"""
        if self._stopper is not None:
            await self._stopper.stop_owner(scope.owner_id)
        for record in await self._registry.list_all(scope):
            await self._registry.delete_archive(scope, record.archive_blob)
            if record.previous_blob is not None:
                await self._registry.delete_archive(scope, record.previous_blob)
        for collection in (INSTALLED_COLLECTION, DATA_COLLECTION):
            docs = await self._query_all(scope, collection)
            if not docs:
                continue
            async with self._storage.unit_of_work(scope) as uow:
                for doc in docs:
                    await uow.documents.delete(
                        scope, collection, doc.id, expected_version=doc.version
                    )
