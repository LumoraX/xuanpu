"""按主人隔离的插件生命周期服务 ``OwnerPluginService``（实现 ``OwnerPluginHost``）。

支持：
- 验签安装（官方市场签名 / 确认风险的市场外包）与升级保留 ``previous_version``；
- 按主人独立开关；
- 一键手动回退，以及升级后首次探活/调用失败自动回退到上一版本；
- 卸载三选一（``keep`` / ``export`` / ``delete``）；
- 所有状态变更在事务内同步落事件（``plugins.PluginInstalled`` 等）。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Protocol

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.plugins.events import (
    PluginInstalled,
    PluginRolledBack,
    PluginToggled,
    PluginUninstalled,
)
from server.kernel.plugins.host_v3.data_store import (
    BlobExportArchiver,
    OwnerWorkerStopper,
    PluginExportArchiver,
    ScopedPluginDataStore,
)
from server.kernel.plugins.host_v3.registry import (
    OwnerPluginRegistry,
    StoredPluginRecord,
    parse_archive_manifest,
)
from server.kernel.plugins.ports import (
    InstalledPlugin,
    PluginRiskNotAccepted,
    PluginSignatureInvalid,
    PluginSource,
    UninstallDataAction,
)
from server.kernel.plugins.trust import signed_by_official, verify_archive_signature
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage
    from spec.plugin import PluginKind
    from spec.signing import ArchiveSignature

logger = logging.getLogger(__name__)


class PluginHealthProbe(Protocol):
    """升级后首次探活回调：返回 ``True`` 表示新版本正常，``False`` 或抛异常触发自动回退。"""

    async def probe(
        self, scope: Scope, record: StoredPluginRecord, archive: bytes
    ) -> bool:
        """对指定主人的已装插件执行一次健康探活。"""
        ...


class OwnerPluginService:
    """按主人隔离的 ``OwnerPluginHost`` 真实现。"""

    def __init__(
        self,
        storage: Storage,
        *,
        clock: Callable[[], datetime],
        official_keys: Sequence[str] = (),
        data_store: ScopedPluginDataStore | None = None,
        archiver: PluginExportArchiver | None = None,
        stopper: OwnerWorkerStopper | None = None,
        probe: PluginHealthProbe | None = None,
    ) -> None:
        """注入核心存储、时钟、官方根公钥与可选数据/导出/worker 协作端口。"""
        self._storage = storage
        self._registry = OwnerPluginRegistry(storage)
        self._clock = clock
        self._official_keys = tuple(official_keys)
        self._data = data_store or ScopedPluginDataStore(storage)
        self._archiver: PluginExportArchiver = archiver or BlobExportArchiver(storage)
        self._stopper = stopper
        self._probe = probe

    @property
    def registry(self) -> OwnerPluginRegistry:
        """暴露只读/内部仓储，供 UI 描述符与 worker 池读取归档。"""
        return self._registry

    @property
    def data_store(self) -> ScopedPluginDataStore:
        """暴露按主人隔离的插件命名空间数据存储。"""
        return self._data

    async def list_installed(
        self, scope: Scope, *, kind: PluginKind | None = None
    ) -> list[InstalledPlugin]:
        """本主人装着的插件，按 ``plugin_id`` 升序。"""
        records = await self._registry.list_all(scope, kind=kind)
        return [rec.plugin for rec in records]

    def _resolve_source(
        self,
        archive: bytes,
        manifest_raw: bytes,
        signature: ArchiveSignature | None,
        *,
        risk_accepted: bool,
    ) -> PluginSource:
        """验签并定来源：签名验不过一律拒；官方签名直装；市场外包需主人确认风险。"""
        if signature is not None and not verify_archive_signature(
            signature, archive, manifest_raw, official_keys=self._official_keys
        ):
            raise PluginSignatureInvalid("插件包的签名验不过")
        if signed_by_official(signature, archive, manifest_raw, official_keys=self._official_keys):
            return "official_market"
        if not risk_accepted:
            raise PluginRiskNotAccepted("这个包不是官方市场签名的，要主人先确认风险")
        return "external_confirmed"

    async def install(
        self,
        scope: Scope,
        archive: bytes,
        *,
        signature: ArchiveSignature | None,
        risk_accepted: bool = False,
    ) -> InstalledPlugin:
        """验签并安装到本主人名下；升级时旧版本记入 ``previous_version`` 供回退。"""
        manifest, raw = parse_archive_manifest(archive)
        source = self._resolve_source(archive, raw, signature, risk_accepted=risk_accepted)
        found = await self._registry.get(scope, manifest.id)
        old_rec = found[0] if found is not None else None
        expected_version = found[1] if found is not None else None
        if old_rec is not None and old_rec.plugin.version == manifest.version:
            raise ConflictError(f"{manifest.id} {manifest.version} 已经装着")

        blob_ref = await self._registry.save_archive(scope, manifest.id, manifest.version, archive)
        plugin = InstalledPlugin(
            plugin_id=manifest.id,
            version=manifest.version,
            kind=manifest.kind,
            isolation=manifest.isolation,
            enabled=True,
            source=source,
            granted_permissions=manifest.permissions,
            installed_at=self._clock(),
            previous_version=old_rec.plugin.version if old_rec is not None else None,
        )
        record = StoredPluginRecord(
            plugin=plugin,
            archive_blob=blob_ref,
            previous=old_rec.plugin if old_rec is not None else None,
            previous_blob=old_rec.archive_blob if old_rec is not None else None,
            manifest_raw=raw.decode("utf-8"),
        )
        label = Label(scope.compartment, "owner")
        async with self._storage.unit_of_work(scope) as uow:
            await self._registry.put_in_uow(uow, scope, record, expected_version=expected_version)
            uow.events.append(
                "plugins.PluginInstalled",
                PluginInstalled(
                    plugin_id=plugin.plugin_id,
                    version=plugin.version,
                    source=plugin.source,
                    previous_version=plugin.previous_version,
                ).model_dump(mode="json"),
                label=label,
            )
        if old_rec is not None and self._stopper is not None:
            await self._stopper.stop_plugin(scope.owner_id, manifest.id)
        return plugin

    async def set_enabled(
        self, scope: Scope, plugin_id: str, *, enabled: bool
    ) -> InstalledPlugin:
        """按主人开或关一个插件；停用时同步回收该主人的该插件活跃 worker。"""
        found = await self._registry.get(scope, plugin_id)
        if found is None:
            raise NotFoundError(f"没有装插件 {plugin_id}")
        old_rec, expected_version = found
        updated_plugin = replace(old_rec.plugin, enabled=enabled)
        updated_rec = replace(old_rec, plugin=updated_plugin)
        label = Label(scope.compartment, "owner")
        async with self._storage.unit_of_work(scope) as uow:
            await self._registry.put_in_uow(
                uow, scope, updated_rec, expected_version=expected_version
            )
            uow.events.append(
                "plugins.PluginToggled",
                PluginToggled(
                    plugin_id=updated_plugin.plugin_id,
                    version=updated_plugin.version,
                    source=updated_plugin.source,
                    enabled=enabled,
                ).model_dump(mode="json"),
                label=label,
            )
        if not enabled and self._stopper is not None:
            await self._stopper.stop_plugin(scope.owner_id, plugin_id)
        return updated_plugin

    async def rollback_plugin(self, scope: Scope, plugin_id: str) -> InstalledPlugin:
        """一键退回上一版（只退一步）；没有上一版抛 ``ConflictError``。"""
        found = await self._registry.get(scope, plugin_id)
        if found is None:
            raise NotFoundError(f"没有装插件 {plugin_id}")
        old_rec, expected_version = found
        if old_rec.previous is None or old_rec.previous_blob is None:
            raise ConflictError(f"{plugin_id} 没有上一版可退")
        from_version = old_rec.plugin.version
        restored_plugin = replace(
            old_rec.previous,
            previous_version=None,
            enabled=old_rec.plugin.enabled,
        )
        restored_archive = await self._registry.load_archive(scope, old_rec.previous_blob)
        _, raw_manifest = parse_archive_manifest(restored_archive)
        restored_rec = StoredPluginRecord(
            plugin=restored_plugin,
            archive_blob=old_rec.previous_blob,
            previous=None,
            previous_blob=None,
            manifest_raw=raw_manifest.decode("utf-8"),
        )
        label = Label(scope.compartment, "owner")
        async with self._storage.unit_of_work(scope) as uow:
            await self._registry.put_in_uow(
                uow, scope, restored_rec, expected_version=expected_version
            )
            uow.events.append(
                "plugins.PluginRolledBack",
                PluginRolledBack(
                    plugin_id=restored_plugin.plugin_id,
                    version=restored_plugin.version,
                    source=restored_plugin.source,
                    from_version=from_version,
                ).model_dump(mode="json"),
                label=label,
            )
        if self._stopper is not None:
            await self._stopper.stop_plugin(scope.owner_id, plugin_id)
        return restored_plugin

    async def probe_or_auto_rollback(self, scope: Scope, plugin_id: str) -> tuple[InstalledPlugin, bool]:
        """对插件执行首次探活；若探活失败且存在上一版本，自动回退到 ``previous_version``。

        Returns:
            ``(当前生效插件, 是否发生了自动回退)``。
        """
        found = await self._registry.get(scope, plugin_id)
        if found is None:
            raise NotFoundError(f"没有装插件 {plugin_id}")
        record, _ = found
        if self._probe is None:
            return record.plugin, False
        archive = await self._registry.load_archive(scope, record.archive_blob)
        healthy = False
        try:
            healthy = await self._probe.probe(scope, record, archive)
        except Exception:
            logger.warning("插件 %s@%s 首次探活异常，检查是否可自动回退", plugin_id, record.plugin.version, exc_info=True)
            healthy = False
        if healthy:
            return record.plugin, False
        if record.previous is not None and record.previous_blob is not None:
            logger.warning(
                "插件 %s@%s 探活失败，自动回退到上一版 %s",
                plugin_id,
                record.plugin.version,
                record.previous.version,
            )
            return await self.rollback_plugin(scope, plugin_id), True
        return record.plugin, False

    async def uninstall(
        self, scope: Scope, plugin_id: str, *, data_action: UninstallDataAction
    ) -> dict[str, Any]:
        """卸载本主人的插件并按主人选择处置数据（保留 / 导出后删 / 删净）。"""
        if data_action not in ("keep", "export", "delete"):
            raise InvalidRequestError(f"不支持的数据处置方式：{data_action!r}")
        found = await self._registry.get(scope, plugin_id)
        if found is None:
            raise NotFoundError(f"没有装插件 {plugin_id}")
        record, expected_version = found
        if self._stopper is not None:
            await self._stopper.stop_plugin(scope.owner_id, plugin_id)

        label = Label(scope.compartment, "owner")
        export_ref: str | None = None
        if data_action == "export":
            zip_bytes, item_count = await self._data.export_zip(scope, plugin_id)
            export_ref = await self._archiver.store_export(
                scope,
                f"{plugin_id}-data-export.zip",
                zip_bytes,
                "application/zip",
                label=label,
            )
            await self._data.delete_all(scope, plugin_id)
        elif data_action == "delete":
            item_count = await self._data.delete_all(scope, plugin_id)
        else:
            item_count = len(await self._data.read_all(scope, plugin_id))

        async with self._storage.unit_of_work(scope) as uow:
            await self._registry.delete_in_uow(
                uow, scope, plugin_id, expected_version=expected_version
            )
            uow.events.append(
                "plugins.PluginUninstalled",
                PluginUninstalled(
                    plugin_id=record.plugin.plugin_id,
                    version=record.plugin.version,
                    source=record.plugin.source,
                    data_action=data_action,
                ).model_dump(mode="json"),
                label=label,
            )
        await self._registry.delete_archive(scope, record.archive_blob)
        if record.previous_blob is not None:
            await self._registry.delete_archive(scope, record.previous_blob)
        return {
            "plugin_id": plugin_id,
            "data_action": data_action,
            "data_items": item_count,
            "export_ref": export_ref,
        }
