"""组合模块 ``workshop``：匠人（L9）：文件、成果、并行与接力。

交出 ``WorkshopApi``、``VaultApi``、``VaultArtifacts`` 三个端口的外壳；真实现（资料库、名册、执行器、
调度器、工坊服务、真删定时）像 ``usage`` 那样在第一次用到时才造——存储等资源要等应用打开之后才有。
登记资料库与工坊的命令、查询，``VaultExportable``，``workflow.TimerFired`` → 30 天真删（``vault.purge``），
工作者 ``workshop.runner``。配置取 ``v1.workshop``。不声明迁移集合：本线只用通用文档与事件。

执行器：``JobExecutor`` 已被 ``overrides`` 交出（测试、评测）就用它；否则按 ``server.sandbox`` 造本机或
Docker 沙盒（参数同 ``server/bootstrap.py::_sandboxes``，不引 ``bootstrap``），接上真匠人执行器。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from server.contexts.vault import events as _vault_events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.vault.api import VaultApi, VaultArtifacts
from server.contexts.vault.application.export import VaultExportable
from server.contexts.vault.application.purge import PurgeHandler, PurgePlanner
from server.contexts.vault.application.service import VaultService
from server.contexts.vault.forms import command_specs as vault_commands
from server.contexts.vault.forms import query_specs as vault_queries
from server.contexts.workshop import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.workshop.adapters.roster import PackageRoster
from server.contexts.workshop.adapters.sandbox_runner import SandboxJobExecutor
from server.contexts.workshop.api import WorkshopApi
from server.contexts.workshop.application.ports import JobExecutor
from server.contexts.workshop.application.runner import JobRunner
from server.contexts.workshop.application.service import WorkshopService
from server.contexts.workshop.forms import command_specs as workshop_commands
from server.contexts.workshop.forms import query_specs as workshop_queries
from server.kernel.gate.ports import UndoRegistry
from server.kernel.models.ports import ModelGateway
from server.kernel.runtime import DockerSandboxProvider, LocalSandboxProvider
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from server.composition import Composer
    from server.contexts.vault.api import ArtifactInfo, FileContent, FileRef, VaultFileInfo
    from server.contexts.workshop.api import ArtisanInfo, JobId, JobSpec, JobStatus
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.workshop import WorkshopSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.export import ExportSink
    from server.kernel.runtime import SandboxProvider
    from server.kernel.scope import Label, Scope

ARTISANS_DIR = Path(__file__).resolve().parents[2] / "plugins" / "artisans"
"""缺省的匠人目录：仓库里的 ``plugins/artisans``。"""

PURGE_HANDLER = "vault.purge"
RUNNER_WORKER = "workshop.runner"


def _now() -> datetime:
    """带时区的当前时间。"""
    return datetime.now(UTC)


def sandboxes(config: ServerConfig) -> SandboxProvider:
    """按 ``server.sandbox`` 造沙盒供给方；参数同 ``bootstrap._sandboxes``（匠人不开连接器沙盒）。"""
    section = config.sandbox
    if section.backend == "local":
        return LocalSandboxProvider()
    return DockerSandboxProvider(
        image=section.image, docker_env=section.docker_env, memory_mb=section.memory_mb,
        cpus=section.cpus, docker_binary=section.docker_binary,
        connector_image=section.connector_image, user=section.user)


class _Parts:
    """造好的真实现。"""

    def __init__(self, storage: Storage, vault: VaultService, service: WorkshopService,
                 runner: JobRunner, planner: PurgePlanner, purge: PurgeHandler,
                 executor: JobExecutor) -> None:
        """收拢各部件。"""
        self.storage = storage
        self.vault = vault
        self.service = service
        self.runner = runner
        self.planner = planner
        self.purge = purge
        self.executor = executor


class _Built:
    """本线的真实现全家：第一次 ``get()`` 时造，之后复用。"""

    def __init__(self, composer: Composer, section: WorkshopSection) -> None:
        """记下要用的端口（延迟取）、配置与（若有）被覆盖的执行器。"""
        self._composer = composer
        self._section = section
        self._storage = composer.require(Storage)
        self._issuer = composer.require(ScopeIssuer)
        self._scheduler = composer.require(Scheduler)
        self._gateway = composer.require(ModelGateway)
        self._parts: _Parts | None = None

    def get(self) -> _Parts:
        """造（或取已造好的）全套真实现。"""
        if self._parts is None:
            self._parts = self._build()
        return self._parts

    def _executor(self, roster: PackageRoster) -> JobExecutor:
        """被覆盖的执行器优先；否则按配置造沙盒里的真匠人执行器。"""
        override = self._composer.ports().get(JobExecutor)
        if override is not None:
            return cast("JobExecutor", override)
        server, section = self._composer.server, self._section
        return SandboxJobExecutor(
            sandboxes(server), roster, self._gateway.get(),
            workspace_root=section.workspace_dir or server.data_dir / "workshop",
            python=section.sandbox_python, extra_readable_roots=section.extra_readable_roots,
            max_output_bytes=section.max_output_bytes)

    def _build(self) -> _Parts:
        """按配置与已打开的端口接起资料库、名册、执行器、调度器、服务与真删定时。"""
        section, storage, issuer = self._section, self._storage.get(), self._issuer.get()
        vault = VaultService(storage, clock=_now)
        roster = PackageRoster(section.artisans_dir or ARTISANS_DIR)
        executor = self._executor(roster)
        runner = JobRunner(storage, issuer, vault, vault, executor, _now,
                           max_parallel=section.max_parallel_jobs,
                           max_seconds=section.max_job_seconds,
                           max_bytes=section.max_output_bytes)
        service = WorkshopService(storage, vault, vault, roster, runner, _now)
        planner = PurgePlanner(self._scheduler.get(), _now, section.purge_after_days)
        purge = PurgeHandler(vault, issuer, _now, section.purge_after_days)
        return _Parts(storage, vault, service, runner, planner, purge, executor)


class _WorkshopFacade:
    """``WorkshopApi`` 的外壳：转调真工坊服务。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    async def dispatch(self, scope: Scope, spec: JobSpec) -> JobId:
        """派一件活。"""
        return await self._built.get().service.dispatch(scope, spec)

    async def status(self, scope: Scope, job_id: JobId) -> JobStatus:
        """查一件活的状态。"""
        return await self._built.get().service.status(scope, job_id)

    async def cancel(self, scope: Scope, job_id: JobId) -> None:
        """取消一件活。"""
        await self._built.get().service.cancel(scope, job_id)

    async def artisans(self, scope: Scope) -> list[ArtisanInfo]:
        """现有的匠人。"""
        return await self._built.get().service.artisans(scope)


class _VaultFacade:
    """``VaultApi`` 与 ``VaultArtifacts`` 的外壳：转调真资料库。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    async def store(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                    label: Label, matter_id: str | None = None,
                    file_id: str | None = None) -> FileRef:
        """存一个文件或给它加一个新版本。"""
        return await self._built.get().vault.store(scope, name, data, content_type, label=label,
                                                   matter_id=matter_id, file_id=file_id)

    async def get(self, scope: Scope, file_id: str, *,
                  version: int | None = None) -> FileContent:
        """取文件内容。"""
        return await self._built.get().vault.get(scope, file_id, version=version)

    async def versions(self, scope: Scope, file_id: str) -> list[FileRef]:
        """一个文件的全部版本。"""
        return await self._built.get().vault.versions(scope, file_id)

    async def list(self, scope: Scope, matter_id: str | None = None) -> list[FileRef]:
        """列文件。"""
        return await self._built.get().vault.list(scope, matter_id)

    async def store_artifact(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                             label: Label, job_id: str, artisan_id: str,
                             commission_id: str | None,
                             matter_id: str | None = None) -> ArtifactInfo:
        """存一份成果。"""
        return await self._built.get().vault.store_artifact(
            scope, name, data, content_type, label=label, job_id=job_id, artisan_id=artisan_id,
            commission_id=commission_id, matter_id=matter_id)

    async def artifact(self, scope: Scope, artifact_id: str) -> ArtifactInfo:
        """取一份成果。"""
        return await self._built.get().vault.artifact(scope, artifact_id)

    async def info(self, scope: Scope, file_id: str) -> VaultFileInfo:
        """取一个文件的概况。"""
        return await self._built.get().vault.info(scope, file_id)

    async def discard_job_artifacts(self, scope: Scope, job_id: str) -> int:
        """丢掉一件没成的派工留下的成果。"""
        return await self._built.get().vault.discard_job_artifacts(scope, job_id)


class _VaultExport:
    """``VaultExportable`` 的外壳：存储与资料库到导出时才取。"""

    name = "vault"

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    def _real(self) -> VaultExportable:
        """接在已打开的存储与真资料库上的导出。"""
        parts = self._built.get()
        return VaultExportable(parts.storage, parts.vault)

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """导出资料库。"""
        await self._real().export(scope, sink)

    async def erase(self, scope: Scope) -> None:
        """删干净资料库。"""
        await self._real().erase(scope)


def compose(composer: Composer) -> None:
    """接上本线：三个端口外壳、命令、查询、导出、真删订阅与调度工作者。"""
    section = cast("WorkshopSection", composer.config_section("workshop"))
    built = _Built(composer, section)
    composer.provide(WorkshopApi, _WorkshopFacade(built))
    facade = _VaultFacade(built)
    composer.provide(VaultApi, facade)
    composer.provide(VaultArtifacts, facade)
    undo = composer.require(UndoRegistry).get
    storage = composer.require(Storage).get
    for spec in vault_commands(vault=lambda: built.get().vault, undo=undo, storage=storage,
                               purge=lambda: built.get().planner):
        composer.register_command(spec)
    for query in vault_queries(vault=lambda: built.get().vault):
        composer.register_query(query)
    for spec in workshop_commands(service=lambda: built.get().service):
        composer.register_command(spec)
    for query in workshop_queries(service=lambda: built.get().service):
        composer.register_query(query)
    composer.register_exportable(_VaultExport(built))

    async def on_timer(envelope: EventEnvelope) -> None:
        """到点的定时交给真删处理器（它只认 ``vault.purge``）。"""
        await built.get().purge.on_timer(envelope)

    async def serve() -> None:
        """调度工作者：恢复干到一半的活，然后按派工调度。"""
        await built.get().runner.serve()

    composer.on_event("workflow.TimerFired", on_timer, PURGE_HANDLER)
    composer.add_worker(RUNNER_WORKER, serve)
