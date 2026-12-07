"""按主人隔离的插件安装注册表与归档存储（M2）。

所有记录存进核心文档存储集合 ``plugins.installed``，归档字节存进按主人隔离的 ``BlobStore``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from server.kernel.errors import PackageInvalidError
from server.kernel.scope import Label
from server.kernel.storage.ports import BlobRef, NotFound
from spec.errors import SpecError
from spec.plugin import (
    IsolationLevel,
    PluginKind,
    PluginManifestV1,
    PluginPermissions,
    read_plugin_manifest,
)

if TYPE_CHECKING:
    from server.kernel.plugins.ports import InstalledPlugin, PluginSource
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage, UnitOfWork

INSTALLED_COLLECTION = "plugins.installed"
"""已安装插件记录的文档集合名（W4-0 契约稿第 10.3 节）。"""

DATA_COLLECTION = "plugins.data"
"""插件命名空间数据的文档集合名（W4-0 契约稿第 10.3 节）。"""

_PAGE_LIMIT = 200


@dataclass(frozen=True)
class StoredPluginRecord:
    """一位主人名下持久化的一条插件安装记录。"""

    plugin: InstalledPlugin
    archive_blob: BlobRef
    previous: InstalledPlugin | None = None
    previous_blob: BlobRef | None = None
    manifest_raw: str = ""


def archive_blob_key(plugin_id: str, version: str) -> str:
    """插件归档在 ``BlobStore`` 中的对象键。"""
    return f"plugins/archives/{plugin_id}/{version}.zip"


def parse_archive_manifest(archive: bytes) -> tuple[PluginManifestV1, bytes]:
    """从 zip 归档读出统一插件清单与原文字节；非法归档或清单抛 ``PackageInvalidError``。"""
    try:
        return read_plugin_manifest(archive)
    except SpecError as exc:
        raise PackageInvalidError(f"插件包不合规范：{exc}") from exc


def _plugin_to_dict(plugin: InstalledPlugin) -> dict[str, Any]:
    """把 ``InstalledPlugin`` 序列化为可落文档的 JSON 字典。"""
    return {
        "plugin_id": plugin.plugin_id,
        "version": plugin.version,
        "kind": plugin.kind,
        "isolation": plugin.isolation,
        "enabled": plugin.enabled,
        "source": plugin.source,
        "granted_permissions": plugin.granted_permissions.model_dump(mode="json", by_alias=True),
        "installed_at": plugin.installed_at.isoformat(),
        "previous_version": plugin.previous_version,
    }


def _dict_to_plugin(raw: dict[str, Any]) -> InstalledPlugin:
    """把文档字典反序列化为 ``InstalledPlugin``。"""
    from server.kernel.plugins.ports import InstalledPlugin as InstalledPluginCls

    perms = PluginPermissions.model_validate(raw["granted_permissions"])
    return InstalledPluginCls(
        plugin_id=str(raw["plugin_id"]),
        version=str(raw["version"]),
        kind=cast("PluginKind", raw["kind"]),
        isolation=cast("IsolationLevel", raw["isolation"]),
        enabled=bool(raw["enabled"]),
        source=cast("PluginSource", raw["source"]),
        granted_permissions=perms,
        installed_at=datetime.fromisoformat(str(raw["installed_at"])),
        previous_version=str(raw["previous_version"]) if raw.get("previous_version") is not None else None,
    )


def _blob_to_dict(ref: BlobRef) -> dict[str, Any]:
    """把 ``BlobRef`` 序列化为字典。"""
    return {"key": ref.key, "size": ref.size, "content_type": ref.content_type}


def _dict_to_blob(raw: dict[str, Any]) -> BlobRef:
    """把字典反序列化为 ``BlobRef``。"""
    return BlobRef(key=str(raw["key"]), size=int(raw["size"]), content_type=str(raw["content_type"]))


def record_to_body(record: StoredPluginRecord) -> dict[str, Any]:
    """把完整安装记录编码为文档正文（顶层保留 ``plugin_id`` 与 ``kind`` 供过滤）。"""
    return {
        "plugin_id": record.plugin.plugin_id,
        "kind": record.plugin.kind,
        "plugin": _plugin_to_dict(record.plugin),
        "archive_blob": _blob_to_dict(record.archive_blob),
        "previous": _plugin_to_dict(record.previous) if record.previous is not None else None,
        "previous_blob": _blob_to_dict(record.previous_blob) if record.previous_blob is not None else None,
        "manifest_raw": record.manifest_raw,
    }


def body_to_record(body: dict[str, Any]) -> StoredPluginRecord:
    """从文档正文还原完整安装记录。"""
    prev_raw = body.get("previous")
    prev_blob_raw = body.get("previous_blob")
    return StoredPluginRecord(
        plugin=_dict_to_plugin(body["plugin"]),
        archive_blob=_dict_to_blob(body["archive_blob"]),
        previous=_dict_to_plugin(prev_raw) if isinstance(prev_raw, dict) else None,
        previous_blob=_dict_to_blob(prev_blob_raw) if isinstance(prev_blob_raw, dict) else None,
        manifest_raw=str(body.get("manifest_raw") or ""),
    )


class OwnerPluginRegistry:
    """按主人隔离的已装插件文档与归档对象仓储。"""

    def __init__(self, storage: Storage) -> None:
        """注入核心存储端口。"""
        self._storage = storage

    async def get(self, scope: Scope, plugin_id: str) -> tuple[StoredPluginRecord, int] | None:
        """读取本主人名下指定插件的安装记录与文档版本号；未安装返回 ``None``。"""
        doc = await self._storage.documents.get(scope, INSTALLED_COLLECTION, plugin_id)
        if doc is None:
            return None
        return body_to_record(doc.body), doc.version

    async def list_all(
        self, scope: Scope, *, kind: PluginKind | None = None
    ) -> list[StoredPluginRecord]:
        """列出本主人名下全部已装插件记录，按 ``plugin_id`` 升序。"""
        where = {"kind": kind} if kind is not None else None
        records: list[StoredPluginRecord] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope, INSTALLED_COLLECTION, where=where, order_by="plugin_id",
                limit=_PAGE_LIMIT, after=after,
            )
            records.extend(body_to_record(doc.body) for doc in page.items)
            if page.next_after is None:
                return sorted(records, key=lambda rec: rec.plugin.plugin_id)
            after = page.next_after

    async def save_archive(
        self, scope: Scope, plugin_id: str, version: str, archive: bytes
    ) -> BlobRef:
        """把插件归档写入本主人的 ``BlobStore``。"""
        label = Label(scope.compartment, "owner")
        return await self._storage.blobs.put(
            scope,
            archive_blob_key(plugin_id, version),
            archive,
            content_type="application/zip",
            label=label,
        )

    async def load_archive(self, scope: Scope, ref: BlobRef) -> bytes:
        """从 ``BlobStore`` 读取本主人的插件归档字节。"""
        return await self._storage.blobs.get(scope, ref)

    async def delete_archive(self, scope: Scope, ref: BlobRef) -> None:
        """删除一个归档对象；已不存在则视为幂等。"""
        try:
            await self._storage.blobs.delete(scope, ref)
        except NotFound:
            return

    async def put_in_uow(
        self,
        uow: UnitOfWork,
        scope: Scope,
        record: StoredPluginRecord,
        *,
        expected_version: int | None,
    ) -> None:
        """在事务内写入或更新插件安装记录。"""
        label = Label(scope.compartment, "owner")
        await uow.documents.put(
            scope,
            INSTALLED_COLLECTION,
            record.plugin.plugin_id,
            record_to_body(record),
            label=label,
            expected_version=expected_version,
        )

    async def delete_in_uow(
        self, uow: UnitOfWork, scope: Scope, plugin_id: str, *, expected_version: int
    ) -> None:
        """在事务内删除插件安装记录。"""
        await uow.documents.delete(
            scope, INSTALLED_COLLECTION, plugin_id, expected_version=expected_version
        )
