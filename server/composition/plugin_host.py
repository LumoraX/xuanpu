"""组合模块 ``plugin_host``：第 4 波 M2（插件出进程与按主人托管）。

段开关是 ``v3.plugin_host.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）；
段关着时什么都不登记，保证零影响。

段生效时交出：
- ``OwnerPluginHost``（按主人隔离的 ``OwnerPluginService``，卸载导出优先写进主人资料库 ``VaultApi``）；
- ``SandboxTestRunner``（断网隔离沙盒单测 ``IsolatedPytestRunner``）；
- ``BrowserSandboxPort``（进程外浏览器沙盒客户端 ``SandboxedBrowserClient``）；
- ``OutOfProcessConnectorHost``（当 ``out_of_process_connections=True`` 时供连接器出进程使用）；
- 领域命令 ``plugins.toggle`` / ``plugins.rollback`` / ``plugins.uninstall`` 与查询
  ``plugins.installed`` / ``plugins.ui_descriptors``；
- ``PluginDataExportable``（导出本主人插件清单与命名空间数据，注销时先停 worker 再删净）；
- 资源 ``plugin_host.workers``（应用停机时自动强杀并清理全部活跃沙盒 worker）。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

from server.composition._clock import clock_of
from server.contexts.vault.api import VaultApi
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.plugins import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.kernel.plugins.host_v3.commands import command_specs, query_specs
from server.kernel.plugins.host_v3.data_store import (
    BlobExportArchiver,
    PluginDataExportable,
    PluginExportArchiver,
)
from server.kernel.plugins.host_v3.lifecycle import OwnerPluginService
from server.kernel.plugins.host_v3.ui_assets import list_ui_descriptors, read_ui_asset
from server.kernel.plugins.ports import (
    BrowserSandboxPort,
    InstalledPlugin,
    OwnerPluginHost,
    SandboxTestRunner,
    UninstallDataAction,
)
from server.kernel.plugins.workers.browser_client import SandboxedBrowserClient
from server.kernel.plugins.workers.connector_worker import OutOfProcessConnectorHost
from server.kernel.plugins.workers.pool import ScopedWorkerPool
from server.kernel.plugins.workers.test_runner import IsolatedPytestRunner
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from server.composition import Composer
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.v3_market import MarketSection
    from server.kernel.config_sections.v3_plugin_host import PluginHostSection
    from server.kernel.connectors.sources import Observation
    from server.kernel.export import ExportSink
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope
    from spec.plugin import PluginKind
    from spec.signing import ArchiveSignature

RESOURCE = "plugin_host.workers"


class _VaultExportArchiver:
    """卸载 ``data_action="export"`` 时把插件导出 zip 存入主人资料库 ``VaultApi``。"""

    def __init__(self, vault: Callable[[], VaultApi]) -> None:
        """延迟取资料库端口。"""
        self._vault = vault

    async def store_export(
        self, scope: Scope, name: str, data: bytes, content_type: str, *, label: Label
    ) -> str:
        """写入资料库并返回文件引用 id。"""
        ref = await self._vault().store(scope, name, data, content_type, label=label)
        return ref.id


class _Built:
    """延迟构造的 M2 插件宿主部件集合（避免组合阶段同步触碰异步存储资源）。"""

    def __init__(
        self,
        composer: Composer,
        section: PluginHostSection,
        market: MarketSection,
    ) -> None:
        """记录延迟依赖与配置段；收尾时检查是否已提供 ``VaultApi``。"""
        self._composer = composer
        self._section = section
        self._market = market
        self._storage = composer.require(Storage)
        self._gate = composer.require(Gate)
        self._clock = clock_of(composer)
        self._has_vault = False
        self._service: OwnerPluginService | None = None
        self._browser: SandboxedBrowserClient | None = None
        self._pool = ScopedWorkerPool(
            idle_seconds=float(section.worker_idle_seconds),
            call_timeout_seconds=float(section.worker_call_timeout_seconds),
            workspace_root=self._workspace_dir("plugin_workers"),
        )
        self._runner = IsolatedPytestRunner(
            workspace_root=self._workspace_dir("plugin_tests"),
        )
        self._connector_host = OutOfProcessConnectorHost(self._pool)
        composer.on_finish(self._on_finish)

    def _workspace_dir(self, name: str) -> Path | None:
        """若拿得到完整配置则在数据目录下分配独立工作区，否则交由系统临时目录。"""
        try:
            return self._composer.server.data_dir / name
        except RuntimeError:
            return None

    def _on_finish(self, composer: Composer) -> None:
        """组合收尾后确定资料库端口是否就绪。"""
        self._has_vault = composer.provided(VaultApi)

    @property
    def pool(self) -> ScopedWorkerPool:
        """活跃沙盒 worker 池。"""
        return self._pool

    @property
    def runner(self) -> IsolatedPytestRunner:
        """断网沙盒单测执行器。"""
        return self._runner

    @property
    def connector_host(self) -> OutOfProcessConnectorHost:
        """进程外连接器调度宿主。"""
        return self._connector_host

    def service(self) -> OwnerPluginService:
        """按主人隔离的插件生命周期服务（首次访问构造并缓存）。"""
        if self._service is None:
            storage = self._storage.get()
            archiver: PluginExportArchiver = (
                _VaultExportArchiver(lambda: cast("VaultApi", self._composer.port(VaultApi)))
                if self._has_vault
                else BlobExportArchiver(storage)
            )
            self._service = OwnerPluginService(
                storage,
                clock=self._clock,
                official_keys=self._market.official_public_keys,
                archiver=archiver,
                stopper=self._pool,
            )
        return self._service

    def browser(self) -> SandboxedBrowserClient:
        """进程外浏览器沙盒客户端（首次访问构造并缓存）。"""
        if self._browser is None:
            self._browser = SandboxedBrowserClient(
                pool=self._pool,
                gate=self._gate.get,
                clock=self._clock,
                max_pages=self._section.browser_max_pages,
                timeout_seconds=float(self._section.worker_call_timeout_seconds),
            )
        return self._browser


class _HostFacade:
    """``OwnerPluginHost`` 的延迟外壳，同时给 ``/v2/plugins/ui`` 提供资产读取入口。"""

    def __init__(self, built: _Built) -> None:
        self._built = built

    async def list_installed(
        self, scope: Scope, *, kind: PluginKind | None = None
    ) -> list[InstalledPlugin]:
        """本主人装着的插件。"""
        return await self._built.service().list_installed(scope, kind=kind)

    async def install(
        self,
        scope: Scope,
        archive: bytes,
        *,
        signature: ArchiveSignature | None,
        risk_accepted: bool = False,
    ) -> InstalledPlugin:
        """验签并安装插件。"""
        return await self._built.service().install(
            scope, archive, signature=signature, risk_accepted=risk_accepted
        )

    async def set_enabled(
        self, scope: Scope, plugin_id: str, *, enabled: bool
    ) -> InstalledPlugin:
        """开或关插件。"""
        return await self._built.service().set_enabled(scope, plugin_id, enabled=enabled)

    async def rollback_plugin(self, scope: Scope, plugin_id: str) -> InstalledPlugin:
        """一键回退上一版本。"""
        return await self._built.service().rollback_plugin(scope, plugin_id)

    async def uninstall(
        self, scope: Scope, plugin_id: str, *, data_action: UninstallDataAction
    ) -> dict[str, Any]:
        """卸载并处置数据。"""
        return await self._built.service().uninstall(scope, plugin_id, data_action=data_action)

    async def list_ui_descriptors(self, scope: Scope) -> list[dict[str, Any]]:
        """本主人已启用的前端槽位与皮肤描述符。"""
        return await list_ui_descriptors(scope, self._built.service().registry)

    async def read_ui_asset(
        self, scope: Scope, plugin_id: str, asset_path: str
    ) -> tuple[bytes, str]:
        """按主人授权安全读取前端插件静态资产。"""
        return await read_ui_asset(scope, self._built.service().registry, plugin_id, asset_path)


class _BrowserFacade:
    """``BrowserSandboxPort`` 的延迟外壳。"""

    def __init__(self, built: _Built) -> None:
        self._built = built

    async def read_rendered(
        self, scope: Scope, url: str, *, purpose: UsagePurpose
    ) -> Observation:
        """在进程外浏览器中只读渲染网页。"""
        return await self._built.browser().read_rendered(scope, url, purpose=purpose)


class _PluginsExportFacade:
    """``PluginDataExportable`` 的延迟外壳。"""

    name = "plugins"

    def __init__(self, built: _Built) -> None:
        self._built = built

    def _real(self) -> PluginDataExportable:
        return PluginDataExportable(self._built._storage.get(), stopper=self._built.pool)

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """导出插件清单与命名空间数据。"""
        await self._real().export(scope, sink)

    async def erase(self, scope: Scope) -> None:
        """停掉活跃 worker 并删净插件数据与归档。"""
        await self._real().erase(scope)


def _worker_resource(pool: ScopedWorkerPool) -> Callable[[ServerConfig], Any]:
    """应用停机时倒序清理全部沙盒 worker 进程组。"""

    @asynccontextmanager
    async def managed(_: ServerConfig) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await pool.close()

    return managed


def compose(composer: Composer) -> None:
    """第 4 波 M2 的组合模块；段关着时什么都不登记。"""
    if not composer.v3_active("plugin_host"):
        return
    section = cast("PluginHostSection", composer.v3_section("plugin_host"))
    market = cast("MarketSection", composer.v3_section("market"))
    built = _Built(composer, section, market)
    composer.add_resource(RESOURCE, _worker_resource(built.pool))
    composer.provide(OwnerPluginHost, _HostFacade(built))
    composer.provide(SandboxTestRunner, built.runner)
    composer.provide(BrowserSandboxPort, _BrowserFacade(built))
    if section.out_of_process_connections:
        composer.provide(OutOfProcessConnectorHost, built.connector_host)
    undo = composer.require(UndoRegistry).get
    for spec in command_specs(service=built.service, undo=undo):
        composer.register_command(spec)
    for query in query_specs(service=built.service):
        composer.register_query(query)
    composer.register_exportable(_PluginsExportFacade(built))
