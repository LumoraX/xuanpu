"""组合模块 ``workshop``：匠人（L9）：文件、成果、并行与接力。

交出 ``WorkshopApi``、``VaultApi``、``VaultArtifacts`` 三个端口的外壳；真实现（资料库、名册、执行器、
调度器、工坊服务、真删定时）像 ``usage`` 那样在第一次用到时才造——存储等资源要等应用打开之后才有。
登记资料库与工坊的命令、查询，``VaultExportable``，``workflow.TimerFired`` → 30 天真删（``vault.purge``），
工作者 ``workshop.runner``。配置取 ``v1.workshop``。不声明迁移集合：本线只用通用文档与事件。

执行器：``JobExecutor`` 已被 ``overrides`` 交出（测试、评测）就用它；否则按 ``server.sandbox`` 造本机或
Docker 沙盒（参数同 ``server/bootstrap.py::_sandboxes``，不引 ``bootstrap``），接上真匠人执行器。
没被覆盖时，组合当下就做两件启动检查：本机后端记一条 WARNING（只供开发：脱离进程组的子进程
活得过收尾）；数据目录、工作区、库文件与对象字节目录落在沙盒可读的目录下就拒绝启动。

第 3 波 N7（``v2.research`` 段生效时）：名册看得到调研匠人、派工可带联网工具（匠人联网代理接
``WebSearch``、``WebPageReader``、``MemoryApi``）、会诊（``consult``/``consult_status``、协调者订阅派工事件、
启动时对账）。段不生效时与第一版逐字相同。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from server.composition._clock import clock_of
from server.contexts.memory.api import MemoryApi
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
from server.contexts.workshop.adapters.scrub_policy import ScrubPolicySource
from server.contexts.workshop.adapters.web_tools import WebToolLimits, WebToolsFactory
from server.contexts.workshop.api import WorkshopApi
from server.contexts.workshop.application.consult import JOB_EVENTS, ConsultCoordinator
from server.contexts.workshop.application.ports import ConsultViews, JobExecutor, WebPageReader
from server.contexts.workshop.application.runner import JobRunner
from server.contexts.workshop.application.service import WorkshopService
from server.contexts.workshop.forms import command_specs as workshop_commands
from server.contexts.workshop.forms import query_specs as workshop_queries
from server.kernel.connectors.sources import WebSearch
from server.kernel.gate.ports import UndoRegistry
from server.kernel.models.ports import ModelGateway
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.runtime import DockerSandboxProvider, LocalSandboxProvider
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from server.composition import Composer
    from server.contexts.vault.api import (
        ArtifactInfo,
        FileContent,
        FileRef,
        OriginKind,
        VaultFileInfo,
    )
    from server.contexts.workshop.api import (
        ArtisanInfo,
        ConsultId,
        ConsultSpec,
        ConsultStatus,
        JobId,
        JobSpec,
        JobStatus,
    )
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.core import CoreSection
    from server.kernel.config_sections.v2_research import ResearchSection
    from server.kernel.config_sections.workshop import WorkshopSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.export import ExportSink
    from server.kernel.runtime import SandboxProvider
    from server.kernel.scope import Label, Scope

ARTISANS_DIR = Path(__file__).resolve().parents[2] / "plugins" / "artisans"
"""缺省的匠人目录：仓库里的 ``plugins/artisans``。"""

PURGE_HANDLER = "vault.purge"
RUNNER_WORKER = "workshop.runner"
CONSULT_HANDLER = "workshop.consult"

logger = logging.getLogger(__name__)

LOCAL_SYSTEM_READABLE_ROOTS: tuple[Path, ...] = tuple(Path(p) for p in (
    "/bin", "/sbin", "/usr", "/System", "/Library", "/opt", "/private/etc", "/private/var/db",
    "/dev", "/Applications/Xcode.app", "/lib", "/lib32", "/lib64", "/etc"))
"""本机沙盒（受限读策略）里总是可读的系统目录：macOS seatbelt 与 Linux bubblewrap 两份的并集。

抄自 ``taifeng_sandbox/local/seatbelt.py`` 与 ``local/bwrap.py`` 的 ``_SYSTEM_READABLE_ROOTS``
（私有名，不在 ``__all__`` 里，不能 import）；那两处变了这里要跟着改。"""


def sandbox_readable_roots(config: ServerConfig, section: WorkshopSection) -> tuple[Path, ...]:
    """匠人沙盒里可读的宿主目录：配置放开的、匠人包所在的，本机后端再加系统目录。"""
    roots = (*section.extra_readable_roots, section.artisans_dir or ARTISANS_DIR)
    if config.sandbox.backend == "local":
        roots = (*roots, *LOCAL_SYSTEM_READABLE_ROOTS)
    return roots


def private_paths(config: ServerConfig, section: WorkshopSection,
                  core: CoreSection) -> tuple[Path, ...]:
    """装着各主人数据的宿主路径：数据目录、工作区根、库文件、对象字节目录。"""
    data = config.data_dir
    paths = [data, section.workspace_dir or data / "workshop"]
    if core.backend == "sqlite":
        paths += [core.sqlite_file(data), core.blob_dir(data)]
    if config.object_store.backend == "local" and config.object_store.local.root is not None:
        paths.append(config.object_store.local.root)
    return tuple(paths)


def check_sandbox_reach(config: ServerConfig, section: WorkshopSection,
                        core: CoreSection) -> None:
    """数据落在沙盒可读的目录下就拒绝启动：那样每位匠人都读得到每位主人的数据（红线 2）。

    Raises:
        ValueError: 某个数据路径（解析后）在某个可读目录之下。
    """
    roots = [root.resolve() for root in sandbox_readable_roots(config, section)]
    for path in private_paths(config, section, core):
        real = path.resolve()
        hit = next((root for root in roots if real == root or real.is_relative_to(root)), None)
        if hit is not None:
            raise ValueError(f"{path} 在匠人沙盒可读的目录 {hit} 之下，各主人的数据会被匠人读到；"
                             "把数据目录、工作区与库文件放到沙盒可读目录之外")


def startup_checks(composer: Composer, section: WorkshopSection) -> None:
    """要开真沙盒时（执行器没被覆盖）的启动检查：本机后端告警，数据可被沙盒读到就拒绝。"""
    if composer.ports().get(JobExecutor) is not None:
        return
    server = composer.server
    check_sandbox_reach(server, section, cast("CoreSection", composer.config_section("core")))
    if server.sandbox.backend == "local":
        logger.warning("匠人用的是本机沙盒后端（seatbelt / bubblewrap），只供开发：脱离进程组的"
                       "子进程活得过派工收尾，不能托管别人的数据；正式部署请用 docker 后端")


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
                 executor: JobExecutor, coordinator: ConsultCoordinator) -> None:
        """收拢各部件。"""
        self.coordinator = coordinator
        self.storage = storage
        self.vault = vault
        self.service = service
        self.runner = runner
        self.planner = planner
        self.purge = purge
        self.executor = executor


class _Built:
    """本线的真实现全家：第一次 ``get()`` 时造，之后复用。"""

    def __init__(self, composer: Composer, section: WorkshopSection,
                 research: ResearchSection | None) -> None:
        """记下要用的端口（延迟取）、配置与（若有）被覆盖的执行器。

        ``research`` 是生效的 ``v2.research`` 段（不生效为 ``None``）：生效时另要搜索、读网页与记忆。
        """
        self._composer = composer
        self._section = section
        self._research = research
        self._web: WebToolsFactory | None = None
        self._storage = composer.require(Storage)
        self._issuer = composer.require(ScopeIssuer)
        self._scheduler = composer.require(Scheduler)
        self._gateway = composer.require(ModelGateway)
        self._now = clock_of(composer)
        self._parts: _Parts | None = None
        if research is not None:
            composer.on_finish(lambda c: self._wire_web(c, research))

    def _wire_web(self, composer: Composer, research: ResearchSection) -> None:
        """收尾时接匠人联网代理：搜索、读网页、记忆都有人交出才接；缺了记 WARNING、不给联网工具。

        同 W3-0 的做法（段开着而端口没人提供时传空并记 WARNING）：只接工坊、不接连接的组合里，
        带联网工具的派工照常跑，匠人拿不到工具，照技能约定写「没法到外面查」的卡点。
        """
        needed = (WebSearch, WebPageReader, MemoryApi, OwnerProfiles)
        missing = [t.__name__ for t in needed if not composer.provided(t)]
        if missing:
            logger.warning("v2.research 开着，但没有 %s：匠人联网代理不接", "、".join(missing))
            return
        policy = ScrubPolicySource(memory=lambda: composer.port(MemoryApi),
                                   profiles=lambda: composer.port(OwnerProfiles))
        self._web = WebToolsFactory(
            search=lambda: composer.port(WebSearch), reader=lambda: composer.port(WebPageReader),
            policy=policy, limits=WebToolLimits(research.web_search_per_job,
                                                research.web_read_per_job,
                                                research.web_read_text_chars))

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
            max_output_bytes=section.max_output_bytes, web_tools=self._web)

    def _build(self) -> _Parts:
        """按配置与已打开的端口接起资料库、名册、执行器、调度器、服务与真删定时。"""
        section, storage, issuer = self._section, self._storage.get(), self._issuer.get()
        vault = VaultService(storage, clock=self._now)
        research = self._research
        roster = PackageRoster(section.artisans_dir or ARTISANS_DIR, research=research is not None)
        executor = self._executor(roster)
        runner = JobRunner(storage, issuer, vault, vault, executor, self._now,
                           max_parallel=section.max_parallel_jobs,
                           max_seconds=section.max_job_seconds,
                           max_bytes=section.max_output_bytes, roster=roster)
        service = WorkshopService(
            storage, vault, vault, roster, runner, self._now, research=research is not None,
            consult_max=research.consult_max_artisans if research is not None else 4)
        planner = PurgePlanner(self._scheduler.get(), self._now, section.purge_after_days)
        purge = PurgeHandler(vault, issuer, self._now, section.purge_after_days)
        coordinator = ConsultCoordinator(service, issuer, vault, vault, self._now)
        return _Parts(storage, vault, service, runner, planner, purge, executor, coordinator)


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

    async def consult(self, scope: Scope, spec: ConsultSpec) -> ConsultId:
        """开一场会诊（段不生效时拒）。"""
        return await self._built.get().service.consult(scope, spec)

    async def consult_status(self, scope: Scope, consult_id: ConsultId) -> ConsultStatus:
        """查一场会诊。"""
        return await self._built.get().service.consult_status(scope, consult_id)

    async def consult_view(self, scope: Scope, consult_id: str) -> dict[str, Any]:
        """会诊的 HTTP 视图（``ConsultViews``）。"""
        return await self._built.get().service.consult_view(scope, consult_id)


class _VaultFacade:
    """``VaultApi`` 与 ``VaultArtifacts`` 的外壳：转调真资料库。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    async def store(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                    label: Label, matter_id: str | None = None,
                    file_id: str | None = None, folder: str | None = None,
                    origin_kind: OriginKind | None = None) -> FileRef:
        """存一个文件或给它加一个新版本（透传 ``folder`` 与组织隔间 ``origin_kind``）。"""
        return await self._built.get().vault.store(
            scope, name, data, content_type, label=label,
            matter_id=matter_id, file_id=file_id, folder=folder, origin_kind=origin_kind,
        )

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
    startup_checks(composer, section)
    research = cast("ResearchSection", composer.v2_section("research")) if (
        composer.v2_active("research")) else None
    built = _Built(composer, section, research)
    workshop = _WorkshopFacade(built)
    composer.provide(WorkshopApi, workshop)
    if research is not None:
        composer.provide(ConsultViews, workshop)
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
        """调度工作者：（段生效时先对一次会诊的账，）恢复干到一半的活，然后按派工调度。"""
        if research is not None:
            await _reconcile(built.get().coordinator)
        await built.get().runner.serve()

    composer.on_event("workflow.TimerFired", on_timer, PURGE_HANDLER)
    composer.add_worker(RUNNER_WORKER, serve)
    if research is not None:
        _compose_consults(composer, built)


async def _reconcile(coordinator: ConsultCoordinator) -> None:
    """启动对账；出错记下、不拦住调度（下一次派工事件还会推进）。"""
    try:
        await coordinator.reconcile_all()
    except Exception:
        logger.exception("启动时会诊对账失败，留给之后的派工事件推进")


def _compose_consults(composer: Composer, built: _Built) -> None:
    """第 3 波：协调者订阅工坊自己的派工事件（会诊文档是通用文档，核心导出已带走、注销已删）。"""
    async def on_job(envelope: EventEnvelope) -> None:
        """派工到终态或卡住：推进它所属的会诊。"""
        await built.get().coordinator.on_job_event(envelope)

    for kind in JOB_EVENTS:
        composer.on_event(kind, on_job, f"{CONSULT_HANDLER}.{kind.rsplit('.', 1)[1]}")
