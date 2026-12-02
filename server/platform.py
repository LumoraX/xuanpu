"""平台：把控制面与运行时的各个部件装配到一起。

接入层（HTTP、命令行）只和 ``Platform`` 打交道。所有外部依赖——存储、密钥保管库、
模型客户端工厂、沙盒供给方、状态面后端——都由构造参数注入，平台代码不读环境变量。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from server.contexts.agenda.reminders.feishu import FeishuNotificationSender
from server.contexts.agenda.reminders.service import ReminderService
from server.contexts.agenda.task_triggers.models import TriggerConfig
from server.contexts.agenda.task_triggers.service import TaskDefinitionService
from server.contexts.agenda.task_triggers.worker import TriggerWorker
from server.contexts.agenda.workspace.service import WorkspaceService
from server.contexts.connections.broker import CredentialBroker
from server.contexts.connections.managed_http import ManagedHttpTools
from server.contexts.connections.providers.wecom import WeComClient
from server.contexts.connections.service import ConnectionService
from server.contexts.connections.tokens import TokenBroker
from server.contexts.evolution.evals import EvalRunner
from server.contexts.experience.dashboard.config import MinimalEntryConfig
from server.contexts.experience.dashboard.service import DashboardService
from server.contexts.organization.approvals.service import ApprovalService
from server.contexts.organization.collaboration.lifecycle import CollaborationLifecycle
from server.contexts.organization.collaboration.notifications import CollaborationNotifications
from server.contexts.organization.directory.lifecycle import OrganizationLifecycle
from server.contexts.organization.directory.service import OrganizationService
from server.contexts.organization.directory.sync import OrganizationSync
from server.contexts.organization.handoffs.service import HandoffService
from server.contexts.organization.shared_matters.context_guard import SharedContexts
from server.contexts.organization.shared_matters.materials import SharedMaterials
from server.contexts.organization.shared_matters.notifications import SharedNotifications
from server.contexts.organization.shared_matters.object_recovery import PublicationRecovery
from server.contexts.organization.shared_matters.service import SharedMatterService
from server.contexts.steward.assistant.service import AssistantRouter
from server.contexts.steward.butler.config import ButlerConfig
from server.contexts.steward.butler.resolver import CatalogArtisanResolver
from server.contexts.steward.butler.service import ButlerService
from server.contexts.steward.butler.trace_link import DispatchTraceBinder, TracedDispatchStore
from server.contexts.steward.proactive.service import ProactiveService
from server.contexts.steward.proactive.worker import ProactiveWorker
from server.contexts.workshop.capabilities.bootstrap import build_capabilities
from server.contexts.workshop.work_tasks.activity import ActivityConfig
from server.contexts.workshop.work_tasks.artifacts import ArtifactService
from server.contexts.workshop.work_tasks.config import DurableExecutionConfig
from server.contexts.workshop.work_tasks.inputs import InputSnapshotService
from server.contexts.workshop.work_tasks.proposals import ActionProposalService
from server.contexts.workshop.work_tasks.registry import TaskRegistry
from server.contexts.workshop.work_tasks.runner import TaskRunner
from server.contexts.workshop.work_tasks.service import WorkTaskService
from server.kernel.audit import AuditLog
from server.kernel.config_sections.baseline import BaselineSection, reject_open_allowlists
from server.kernel.connectors.connector_process import install_kernel_mcp_log_guard
from server.kernel.connectors.manual import ManualConnectorService
from server.kernel.errors import (
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
)
from server.kernel.gate.call_context import CallContextSigner, HumanContextSigner
from server.kernel.ids import new_id
from server.kernel.owner.identity.feishu import DEFAULT_TIMEOUT_SECONDS, FeishuClient
from server.kernel.owner.identity.listeners import CLOSE_SESSIONS, CloseUserSessions
from server.kernel.owner.identity.service import IdentityService
from server.kernel.owner.identity.wecom_login import WeComLogin
from server.kernel.owner.tenancy import (
    ApiKeyRecord,
    Principal,
    QuotaLimits,
    Role,
    Tenant,
    generate_api_key,
    is_owner_id,
    parse_api_key,
    validate_tenant_id,
    verify_metrics_token,
    verify_root_key,
    verify_secret,
)
from server.kernel.plugins.builtin_registry import refuse_reserved_secret
from server.kernel.plugins.packages import PackageRegistry
from server.kernel.quota import QuotaGuard
from server.kernel.runtime.assembler import (
    LocalStateBackends,
    RuntimeAssembler,
    RuntimeDefaults,
    StateBackendFactory,
)
from server.kernel.runtime.events import SubmissionIndex
from server.kernel.runtime.sessions import SessionManager
from server.kernel.storage.objectstore import LocalObjectStore
from server.kernel.telemetry.metrics import PlatformMetrics

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    import httpx

    from server.contexts.connections.models import ConnectionConfig
    from server.contexts.memory.knowledge.service import KnowledgeConfig
    from server.contexts.memory.people.google_client import GoogleContactsClient
    from server.contexts.memory.people.google_config import GoogleContactsConfig
    from server.contexts.organization.collaboration.models import CollaborationConfig
    from server.contexts.organization.directory.config import OrganizationConfig
    from server.contexts.organization.shared_matters.models import SharedMatterConfig
    from server.contexts.steward.butler.resolver import ArtisanResolver
    from server.contexts.workshop.capabilities.config import CapabilityDeliveryConfig
    from server.kernel.config import CallContextConfig
    from server.kernel.models.routing import ModelClientFactory
    from server.kernel.owner.identity.service import IdentitySettings
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.plugins.builtin.channel_plugins import ChannelTransport
    from server.kernel.plugins.marketplace.config import MarketplaceConfig
    from server.kernel.runtime.instance_guard import InstanceGuard
    from server.kernel.runtime.sandbox import SandboxProvider
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.storage.objectstore import ObjectStore

ROOT_PRINCIPAL = Principal(role="platform_admin", tenant_id=None, key_id="root")


@dataclass(frozen=True)
class IssuedKey:
    """刚签发的 API key。完整的 key 只在这里出现一次。"""

    key: str
    record: ApiKeyRecord


from server.kernel.runtime.instance_guard import FileInstanceGuard

logger = logging.getLogger(__name__)


def _refuse_shadow(tenant_id: str) -> None:
    """主人的影子租户不经 /v1 管理入口：当作不存在（不透露它在不在）。"""
    if is_owner_id(tenant_id):
        raise NotFoundError(f"租户 {tenant_id!r} 不存在")


class Platform:
    """平台的装配结果。"""

    def __init__(
        self,
        *,
        store: ControlPlaneStore,
        identity_store: IdentityStore,
        identity_settings: IdentitySettings,
        vault: SecretVault,
        models: ModelClientFactory,
        sandboxes: SandboxProvider,
        data_dir: Path,
        root_key_hash: str,
        metrics_token_hash: str | None = None,
        call_context: CallContextConfig | None = None,
        instance_guard: InstanceGuard | None = None,
        objects: ObjectStore | None = None,
        states: StateBackendFactory | None = None,
        defaults: RuntimeDefaults | None = None,
        instance_id: str | None = None,
        lease_seconds: float = 60.0,
        shutdown_drain_seconds: float = 0.0,
        feishu_transport: httpx.AsyncBaseTransport | None = None,
        durable_execution: DurableExecutionConfig | None = None,
        task_triggers: TriggerConfig | None = None,
        task_activity: ActivityConfig | None = None,
        connections: ConnectionConfig | None = None,
        organization: OrganizationConfig | None = None,
        capability_delivery: CapabilityDeliveryConfig | None = None,
        marketplace: MarketplaceConfig | None = None,
        knowledge: KnowledgeConfig | None = None,
        shared_matters: SharedMatterConfig | None = None,
        handoffs: CollaborationConfig | None = None,
        approvals: CollaborationConfig | None = None,
        butler: ButlerConfig | None = None,
        minimal_entry: MinimalEntryConfig | None = None,
        google_contacts: GoogleContactsConfig | None = None,
        google_contacts_client: GoogleContactsClient | None = None,
        manual_http_transport: httpx.AsyncBaseTransport | None = None,
        proactive_interval: float = 1800.0,
        proactive_scan_seconds: float = 60.0,
        baseline: BaselineSection | None = None,
        im_outreach_transport: ChannelTransport | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        """
        Args:
            store: 控制面存储。
            identity_store: 身份存储（员工、登录会话等），与控制面同一后端。
            identity_settings: 身份域的平台级设置（``public_url`` 与 ``identity`` 配置段，
                经 ``IdentitySettings.from_config`` 构造）。
            vault: 密钥保管库。
            models: 模型客户端工厂。
            sandboxes: 沙盒供给方。
            data_dir: 平台数据目录（业务包的本地缓存、工作区；local 状态面下还有会话
                存储）。只能归一个进程独占，不能被多个进程共用：业务包缓存的锁只在进程内，
                启动时还会清掉暂存目录的残留。
            root_key_hash: 平台根凭据的摘要。
            metrics_token_hash: 指标抓取令牌的摘要；None 不开指标端点。指标本身总在计，
                只是不对外。
            call_context: 可选的部署级 HTTP 调用签名配置；None 不为连接器签发身份。
            objects: 对象存储，业务包归档的正本放在这里；None 用 ``<data_dir>/objects``
                下的本机目录（只适合单机试用，多实例必须注入共用的对象存储）。
            states: 状态面后端工厂；None 用内核的本机默认实现。
            defaults: 运行时默认参数。
            instance_id: 本实例的标识；None 则随机生成。
            lease_seconds: 会话租约时长。
            shutdown_drain_seconds: 关闭时给在途对话多少时间跑完。
            feishu_transport: 调飞书接口用的 httpx 传输；None 用默认的（直连飞书）。飞书的两个
                基地址来自 ``identity_settings``。
            butler: 管家（R5-C）开关与预算；None 时关闭。
            minimal_entry: 极简入口（R5-E）按租户启用；None 时全部租户仍是旧页。
            baseline: 底线修复（L14）的开关：造匠、市场、各内置插件；None 用第一版的安全
                默认值（造匠、市场、浏览器、IM 外推都关着）。
            im_outreach_transport: IM 外推插件的发送器；只在 ``baseline`` 打开 IM 外推时用到。
            now: 取当前时间的函数，测试时可替换。

        Raises:
            ValueError: ``durable_execution``、``task_triggers``、``task_activity`` 任一打开而
                ``tenant_ids`` 为空（空名单不再表示全部租户）。
        """
        # 启动前先拦住「打开了但名单为空」的开关，免得空名单被当成对全部租户开放
        reject_open_allowlists({
            "durable_execution": durable_execution or DurableExecutionConfig(),
            "task_triggers": task_triggers or TriggerConfig(),
            "task_activity": task_activity or ActivityConfig(),
        })
        self.baseline = baseline if baseline is not None else BaselineSection()
        # 内核 MCP 客户端会把连接器 stdout 上的非 JSON 行原样写进日志；平台装配时给这些
        # logger 挂上过滤器（只记长度、截断长参数，见 connector_process 模块说明）
        install_kernel_mcp_log_guard()
        self._instance_guard = instance_guard or FileInstanceGuard(data_dir)
        self._instance_guard.on_lost = self._ownership_lost
        self._started = False
        self._closed = False
        self._close_lock = asyncio.Lock()
        self._failure_cleanup: asyncio.Task[None] | None = None
        self.store = store
        self.vault = vault
        self.data_dir = data_dir
        self.objects: ObjectStore = (
            objects if objects is not None else LocalObjectStore(data_dir / "objects")
        )
        self.instance_id = instance_id or new_id("inst")
        self.node_addr: str | None = None
        self._root_key_hash = root_key_hash
        self._metrics_token_hash = metrics_token_hash
        self._drain_seconds = shutdown_drain_seconds
        self._now = now
        import hashlib

        from server.kernel.telemetry.transcripts.reader import NodeTicketSigner, TranscriptReader

        # 节点间签名票据密钥派生自平台根哈希，同集群配置下多节点自动一致
        ticket_secret = hashlib.sha256(f"xuanpu-node-ticket:{root_key_hash}".encode()).digest()
        self.transcript_signer = NodeTicketSigner(ticket_secret, now=now)
        self.transcripts = TranscriptReader(
            data_dir=data_dir,
            node_id=self.instance_id,
            store=store.transcript_store,
            objects=self.objects,
            signer=self.transcript_signer,
        )
        # 三个 gauge 的回调在抓取时才调用：会话管理与运行时组装器在下面才建好
        self.metrics = PlatformMetrics(
            sessions_live=lambda: self.sessions.held_sessions(),
            turns_in_flight=lambda: self.sessions.in_flight_turns(),
            runtimes_live=lambda: self.runtimes.live_runtimes(),
        )
        self.audit = AuditLog(store, now=now, metrics=self.metrics)
        self.coordination = store.coordination_store
        self.coordination.bind_identity(identity_store)
        self.organization = OrganizationService(self.coordination, identity_store, store,
                                                config=organization, now=now)
        self.organization_lifecycle = OrganizationLifecycle(self.organization)
        self.shared_matters = SharedMatterService(self.organization, config=shared_matters)
        self.identity = IdentityService(
            store=identity_store,
            control_plane=store,
            settings=identity_settings,
            vault=vault,
            audit=self.audit,
            feishu=FeishuClient(
                identity_settings.feishu_open_base,
                identity_settings.feishu_accounts_base,
                transport=feishu_transport,
                timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
            ),
            metrics=self.metrics,
            now=now,
        )
        self.notification_sender = FeishuNotificationSender(
            control=store, identity=identity_store, vault=vault,
            open_base=identity_settings.feishu_open_base, transport=feishu_transport,
        )
        self.reminders = ReminderService(
            store=store.reminder_store, control=store, identity=identity_store,
            audit=self.audit, sender=self.notification_sender, now=now,
        )
        self.connections = ConnectionService(store.connection_store,store,identity_store,
                                             config=connections,now=now)
        self.wecom_provider = WeComClient()
        self.connection_tokens = TokenBroker(self.connections,vault,self.wecom_provider)
        self.connection_broker = CredentialBroker(self.connections,self.connection_tokens,self.wecom_provider)
        self.organization_sync = OrganizationSync(self.organization, self.connection_broker)
        self.wecom_login = WeComLogin(self.connections,self.connection_tokens,self.wecom_provider,identity_settings)
        self.workspace = WorkspaceService(
            store=store.workspace_store, control=store, identity=identity_store,
            objects=self.objects, now=now,
        )
        self.shared_materials = SharedMaterials(self.shared_matters, self.workspace.store, self.objects)
        self.handoffs = HandoffService(self.shared_materials, config=handoffs)
        self.approvals = ApprovalService(self.handoffs, config=approvals)
        self.collaboration_notifications = CollaborationNotifications(self.approvals)
        self.collaboration_lifecycle = CollaborationLifecycle(self.approvals)
        self.organization_lifecycle.register(self.collaboration_lifecycle.recover)
        self.shared_contexts = SharedContexts(self.shared_materials)
        self.shared_notifications = SharedNotifications(self.shared_matters)
        self.workspace.source_history.bind(self.shared_contexts)
        self.shared_publication_recovery = PublicationRecovery(self.shared_materials)
        store.workspace_store.configure_activity(task_activity or ActivityConfig())
        self.quota = QuotaGuard(store, now=now)
        self.packages = PackageRegistry(
            store, self.audit, data_dir=data_dir, objects=self.objects, now=now
        )
        from server.kernel.plugins.marketplace.service import MarketplaceService

        self.marketplace = MarketplaceService(self.packages, vault, config=marketplace)
        self.connections.packages=self.packages
        self.capabilities = build_capabilities(self.organization, self.packages, self.objects,
            vault, sandboxes, self.audit, data_dir, defaults, capability_delivery)
        durable = durable_execution or DurableExecutionConfig()
        self.manual_connectors = ManualConnectorService(packages=self.packages, vault=vault,
            audit=self.audit, signer=None if call_context is None else HumanContextSigner(
                config=call_context, vault=vault, now=now), transport=manual_http_transport)
        self.work_tasks = WorkTaskService(self.workspace, self.packages,
            process_owner=self.instance_id, now=now, durable=durable)
        self.work_tasks.admission = self.capabilities.admission
        self.butler_config = butler or ButlerConfig()
        self.minimal_entry = minimal_entry or MinimalEntryConfig()
        catalog_artisans = CatalogArtisanResolver(self.packages, self.workspace, durable)
        catalog_artisans.admission = self.capabilities.admission
        self.artisans: ArtisanResolver = catalog_artisans
        defaults = replace(defaults or RuntimeDefaults(),
                           trace_binder=DispatchTraceBinder(store, self.work_tasks.store))
        # 派工的建与改都经这一层，派工 span 随之写进管家的 trace
        self.dispatches = TracedDispatchStore(store.dispatch_store, store.trace_store,
                                              lambda: self.runtimes.defaults.execution_trace)
        submissions = SubmissionIndex()
        self.managed_connections=ManagedHttpTools(self.connection_broker,store,submissions)
        self.runtimes = RuntimeAssembler(
            data_dir=data_dir,
            models=models,
            sandboxes=sandboxes,
            states=states or LocalStateBackends(),
            vault=vault,
            audit=self.audit,
            submissions=submissions,
            managed_connections=self.managed_connections,
            context_signer=None if call_context is None else CallContextSigner(
                config=call_context, store=store, vault=vault, now=now),
            defaults=defaults,
            packages=self.packages,
            now=now,
        )
        self.sessions = self._session_manager(submissions, lease_seconds)
        self.sessions.admission = self.capabilities.admission
        # 一轮内每次模型调用前复核能力依据（纳管包；未纳管照旧放行）
        self.runtimes.capability_admission = self.capabilities.admission.check
        self.capabilities.evaluations.sessions = self.sessions
        from server.contexts.memory.knowledge.service import KnowledgeService

        self.knowledge = KnowledgeService(self.workspace, store.knowledge_store, config=knowledge, now=now)
        from server.contexts.memory.people.service import PeopleService

        self.people = PeopleService(
            store=store.people_store,
            workspace=self.workspace,
            objects=self.objects,
            reminders=self.reminders,
            now=now,
        )
        from server.contexts.memory.people.google_config import GoogleContactsConfig as _GConfig
        from server.contexts.memory.people.google_service import GoogleContactsService

        self.google_contacts = GoogleContactsService(
            config=google_contacts or _GConfig(),
            store=store.google_contacts_store,
            people=self.people,
            workspace=self.workspace,
            identity=self.identity,
            vault=vault,
            client=google_contacts_client,
            now=now,
        )
        # 共享事项材料也可登记为知识来源，每次使用都按当前共享授权复核
        self.knowledge.shared = self.shared_materials
        from server.contexts.memory.knowledge.memory import WorkMemoryService

        self.work_memory = WorkMemoryService(self.knowledge, store.memory_store)
        from server.contexts.workshop.outcomes.service import OutcomeService

        self.outcomes = OutcomeService(self.capabilities, self.workspace, store.binding_store, now=now)
        from server.contexts.workshop.outcomes.acceptance import AcceptanceService

        self.acceptance = AcceptanceService(self.capabilities, store.binding_store)
        self.packages.managed_guard = self.capabilities.admission.managed
        from server.kernel.telemetry.tracing.retention import TraceRetention

        self.trace_retention = TraceRetention(
            store.trace_store, self.runtimes.defaults.execution_trace, now=now, data_dir=data_dir)
        self.runtimes.bind_sources(self.shared_contexts)
        self.sessions.bind_sources(self.shared_contexts)
        self.task_actions = ActionProposalService(self.workspace, self.work_tasks.store,
                                                 reminders=self.reminders, now=now)
        self.task_runner = TaskRunner(self.work_tasks.store, self.packages, self.runtimes, self.sessions,
            InputSnapshotService(self.workspace, data_dir / 'input-snapshots'),
            ArtifactService(self.workspace, self.work_tasks.store, now=now), self.task_actions)
        self.task_registry = TaskRegistry(self.work_tasks.store, self.task_runner,
            process_owner=self.instance_id, now=now, cleanup=self.task_runner.release,
            close_resources=self.task_runner.close, recover=self.task_runner.recover, actions=self.task_actions, durable=durable,
            ordinary_turns=self.sessions.ordinary_turns)
        self.work_tasks.connections=self.connections
        self.task_registry.connections=self.connections
        self.work_tasks.executor = self.task_registry
        self.task_definitions=TaskDefinitionService(self.work_tasks,now=now,config=task_triggers or TriggerConfig())
        self.trigger_worker=TriggerWorker(self.task_definitions)
        self.assistant = AssistantRouter(self, models, now=now)
        from server.contexts.memory.knowledge.contexts import KnowledgeContexts

        # 受保护知识问答：采样走助理路由同一配额与计量，来源删除即时使依赖上下文失效
        self.knowledge_contexts = KnowledgeContexts(self.knowledge, store.context_store, self.assistant.sample_protected)
        self.knowledge.removal_listeners.append(self.knowledge_contexts.source_removed)
        from server.kernel.plugins.host import PluginHost

        self.plugins = PluginHost(self, data_dir=data_dir, now=now)
        self.butler = ButlerService(self, models, data_dir=data_dir, now=now)
        from server.contexts.vault.artifacts.service import TraceArtifactService

        self.trace_artifacts = TraceArtifactService(
            store=store.trace_artifact_store,
            objects=self.objects,
            workspace=self.workspace,
            node_id=self.instance_id,
            now=now,
        )
        self.task_runner.trace_artifacts = self.trace_artifacts
        from server.contexts.evolution.forge.releases import ReleaseLedgerService
        from server.contexts.evolution.forge.service import ArtisanForgeService

        self.releases = ReleaseLedgerService(store.release_store, now=now)
        self.forge = ArtisanForgeService(self, self.releases, data_dir=data_dir, now=now)
        from server.kernel.plugins.builtin_registry import register_builtin_plugins

        # 内置插件按 v1.baseline 的开关逐个登记，关着的连模块都不导入
        register_builtin_plugins(self, self.baseline.builtin_plugins,
                                 im_transport=im_outreach_transport)
        self.dashboard = DashboardService(self, now=now)
        self.proactive = ProactiveService(workspace=self.workspace, control=store,
            identity=identity_store, sample=self.assistant.sample_proactive, now=now,
            semantic_interval=proactive_interval, reminders=self.reminders)
        self.proactive_worker = ProactiveWorker(
            self.proactive,
            scan_seconds=proactive_scan_seconds,
            briefings_scan=self.butler.briefings.scan_once,
        )
        # 员工停用后关掉他名下的会话：身份域不依赖运行时，监听者在这里接上会话管理
        self.identity.disabling.register("close_work_tasks", self.task_registry)
        self.identity.disabling.register("revoke_organization", self.organization_lifecycle)
        self.identity.disabling.register("close_task_triggers", self.task_definitions)
        self.identity.disabling.register(
            CLOSE_SESSIONS, CloseUserSessions(store=store, sessions=self.sessions)
        )
        self.evals = EvalRunner(self.sessions, self.packages, self.audit)

    def _session_manager(
        self, submissions: SubmissionIndex, lease_seconds: float
    ) -> SessionManager:
        """会话管理：用上已经建好的控制面部件、身份存储、运行时组装器、指标与本地 Transcript 落盘器。"""
        from server.kernel.telemetry.transcripts.recorder import TranscriptSinkConfig

        sink = TranscriptSinkConfig(
            data_dir=self.data_dir,
            objects=self.objects,
            node_id=self.instance_id,
            node_addr=self.node_addr,
            now=self._now,
        )
        return SessionManager(
            store=self.store,
            users=self.identity.store,
            packages=self.packages,
            runtimes=self.runtimes,
            quota=self.quota,
            audit=self.audit,
            submissions=submissions,
            metrics=self.metrics,
            instance_id=self.instance_id,
            lease_seconds=lease_seconds,
            transcript_sink=sink,
            now=self._now,
        )

    @property
    def available(self) -> bool:
        """丢失持有权或关闭后，不接受新的HTTP工作。"""
        return self._started and not self._closed and not self._instance_guard.lost

    def _ownership_lost(self) -> None:
        """同步停接单，再独立取消后台和在途工作；不能自动重连续跑。"""
        self.sessions.stop_accepting()
        if self._failure_cleanup is None:
            self._failure_cleanup = asyncio.create_task(self.close())
            self._failure_cleanup.add_done_callback(self._cleanup_finished)

    @staticmethod
    def _cleanup_finished(task: asyncio.Task[None]) -> None:
        """异常清理的失败必须可见，不能变成无人观察的任务异常。"""
        if not task.cancelled() and task.exception() is not None:
            logger.error("持有权丢失后的清理失败", exc_info=task.exception())

    async def start(self) -> None:
        """先获得单实例持有权，再启动全部后台工作。"""
        if self._started:
            return
        if self._closed:
            raise RuntimeError("已关闭的平台不能重新启动")
        await self._instance_guard.acquire()
        try:
            await self.packages.start()
            await self.capabilities.installations.preflight.inventory.recover()
            # 上次进程里没跑完的能力评测标 interrupted，不自动重放（R4-C0）
            await self.capabilities.evaluations.recover(list(self.capabilities.config.tenants))
            if self._closed or self._instance_guard.lost:
                raise RuntimeError("启动准备期间已关闭或丢失持有权")
            await self.sessions.start()
            await self.organization_lifecycle.recover_all()
            self.organization_lifecycle.start()
            await self.shared_publication_recovery.recover_all()
            self.shared_publication_recovery.start()
            await self.shared_notifications.recover_all()
            self.shared_notifications.start()
            await self.task_registry.open()
            self.trigger_worker.start()
            self.identity.start()
            self.reminders.start()
            self.proactive_worker.start()
            self.trace_retention.start()
            self.butler.start()
            await self.plugins.mount_all()
            self._started = True
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        """全部后台、执行及审计清理后才释放持有权，重复关闭也等待同一次清理。"""
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            self.sessions.stop_accepting()
            errors: list[BaseException] = []
            actions = (self.plugins.close,
                       self.shared_notifications.close, self.shared_publication_recovery.close, self.shared_materials.publications.close,
                       self.capabilities.evaluations.close,
                       self.capabilities.installations.preflight.inventory.close,
                       self.organization_lifecycle.close, self.trigger_worker.close, self.task_registry.close, self.proactive_worker.close, self.reminders.close,
                       self.notification_sender.close, self.assistant.close, self.butler.close, self.trace_retention.close,
                       self.identity.maintenance.close, self.identity.disabling.close,
                       self._shutdown_sessions, self.runtimes.close, self.identity.close, self.wecom_provider.close,
                       self.google_contacts.close)
            for action in actions:
                try:
                    await action()
                except BaseException as exc:
                    errors.append(exc)
            if errors:
                # 无法证明工作已退场时保留持有权，必须由进程退出释放。
                raise BaseExceptionGroup("平台清理失败（持有权保留，需进程退出）", errors)
            await self._instance_guard.close()

    async def _shutdown_sessions(self) -> None:
        """丢锁时不等待业务排空，正常关闭按配置等待。"""
        await self.sessions.shutdown(drain_seconds=0 if self._instance_guard.lost else self._drain_seconds)

    # --- 认证 ---

    @property
    def metrics_enabled(self) -> bool:
        """是否开了指标端点（配了抓取令牌的摘要）。"""
        return self._metrics_token_hash is not None

    def verify_metrics_token(self, presented: str) -> bool:
        """校验指标抓取令牌；没开指标端点时总是 False。抓取令牌不是调用者身份。"""
        if self._metrics_token_hash is None:
            return False
        return verify_metrics_token(presented, self._metrics_token_hash)

    async def authenticate(self, presented: str, *, act_as: str | None = None) -> Principal:
        """由调用方出示的凭据（根凭据或 API key）得到调用者身份。

        各种失败（格式不对、不存在、已吊销、密钥不符、租户停用）对外是同一个提示，
        不让调用方据此探测凭据或租户是否存在。浏览器登录（cookie）不走这里，见
        ``IdentityService.authenticate_login``。

        Args:
            presented: 出示的凭据。
            act_as: 代哪名员工调用（请求头 ``X-Xuanpu-Act-As``）；None 不代。规则见
                ``IdentityService.act_as``；根凭据不能代员工调用。

        Raises:
            AuthenticationError: 凭据无效。
            PermissionDeniedError: 凭据有效，但不允许这次代员工调用。
        """
        if verify_root_key(presented, self._root_key_hash):
            if act_as is not None:
                raise PermissionDeniedError("根凭据不能代员工调用")
            return ROOT_PRINCIPAL
        record = await self._verify_api_key(presented)
        if act_as is not None:
            return await self.identity.act_as(record, act_as)
        return Principal(role=record.role, tenant_id=record.tenant_id, key_id=record.key_id)

    async def _verify_api_key(self, presented: str) -> ApiKeyRecord:
        """校验 API key，返回它的记录；key 所在的租户必须启用。

        Raises:
            AuthenticationError: 格式不对、不存在、已吊销、密钥不符、租户停用，同一句提示。
        """
        key_id, secret = parse_api_key(presented)
        record = await self.store.get_api_key(key_id)
        # 记录不存在时也做一次比较，让两种情况耗时相近
        matched = verify_secret(secret, record.secret_hash if record else "0" * 64)
        if record is None or not matched or not record.active:
            raise AuthenticationError("凭据无效")
        tenant = await self.store.get_tenant(record.tenant_id)
        if tenant is None or tenant.status != "active":
            raise AuthenticationError("凭据无效")
        return record

    # --- 租户与凭据 ---

    async def create_tenant(
        self,
        principal: Principal,
        *,
        tenant_id: str,
        name: str,
        quota: QuotaLimits | None = None,
    ) -> Tenant:
        """新建租户。主人 id 形状的标识只属于主人开户建的影子租户，这里不许用。"""
        principal.require_platform_admin()
        if is_owner_id(tenant_id):
            raise ConflictError("租户标识不能是主人 id 的形状")
        tenant = Tenant(
            tenant_id=validate_tenant_id(tenant_id),
            name=name,
            quota=quota or QuotaLimits(),
            created_at=self._now(),
        )
        await self.store.create_tenant(tenant)
        await self.audit.control(principal, tenant_id, "tenant_created", {"name": name})
        return tenant

    async def set_tenant_status(self, principal: Principal, tenant_id: str, status: str) -> Tenant:
        """启用或停用租户。停用后该租户的凭据立即失效。"""
        principal.require_platform_admin()
        if status not in ("active", "suspended"):
            raise ConflictError(f"未知的租户状态：{status!r}")
        _refuse_shadow(tenant_id)
        tenant = await self.store.get_tenant(tenant_id)
        if tenant is None:
            raise NotFoundError(f"租户 {tenant_id!r} 不存在")
        updated = Tenant(
            tenant_id=tenant.tenant_id,
            name=tenant.name,
            status=status,  # type: ignore[arg-type]
            quota=tenant.quota,
            created_at=tenant.created_at,
        )
        await self.store.update_tenant(updated)
        await self.audit.control(principal, tenant_id, "tenant_status_changed", {"status": status})
        return updated

    async def set_tenant_quota(
        self, principal: Principal, tenant_id: str, quota: QuotaLimits
    ) -> Tenant:
        """整体替换租户的配额（没给的项就是不限）。配额每次检查都现读，改完立即生效。

        审计里记下改之前与改之后的三项。
        """
        principal.require_platform_admin()
        _refuse_shadow(tenant_id)
        tenant = await self.store.get_tenant(tenant_id)
        if tenant is None:
            raise NotFoundError(f"租户 {tenant_id!r} 不存在")
        updated = dataclasses.replace(tenant, quota=quota)
        await self.store.update_tenant(updated)
        await self.audit.control(
            principal,
            tenant_id,
            "tenant_quota_changed",
            {"before": dataclasses.asdict(tenant.quota), "after": dataclasses.asdict(quota)},
        )
        return updated

    async def issue_key(
        self,
        principal: Principal,
        *,
        tenant_id: str | None,
        name: str,
        role: Role,
        act_as_users: bool = False,
    ) -> IssuedKey:
        """签发 API key。

        平台管理员可以给任何租户签发；租户管理员只能给自己的租户签发；租户成员不能签发（包括
        代员工调用的成员，其生效角色是成员）。``act_as_users`` 为真时授予代员工调用的能力，
        只有平台管理员（运营方）能授予：租户管理员若能自授，就能以成员身份读成员的私人内容
        （红线 2；L1 契约变更请求 1）。主人的影子租户（租户标识是主人 id）一律当作不存在：
        运营方不能经 /v1 拿到进入主人私人状态的凭据（L1 契约变更请求 3）。
        """
        if act_as_users and principal.role != "platform_admin":
            raise PermissionDeniedError("代员工调用只能由平台运营方授予")
        if principal.role == "platform_admin":
            if tenant_id is None:
                raise ConflictError("平台管理员签发凭据时必须指定租户")
            target = tenant_id
        else:
            target = principal.require_tenant_admin()
            if tenant_id not in (None, target):
                raise NotFoundError("租户不存在")
        if role == "platform_admin":
            raise ConflictError("平台管理员身份只来自根凭据，不能签发")
        _refuse_shadow(target)
        if await self.store.get_tenant(target) is None:
            raise NotFoundError(f"租户 {target!r} 不存在")
        key, key_id, secret_hash = generate_api_key()
        record = ApiKeyRecord(
            key_id=key_id,
            tenant_id=target,
            name=name,
            role=role,
            secret_hash=secret_hash,
            created_at=self._now(),
            can_act_as_user=act_as_users,
        )
        await self.store.create_api_key(record)
        await self.audit.control(
            principal,
            target,
            "api_key_issued",
            {"key_id": key_id, "name": name, "role": role, "act_as_users": act_as_users},
        )
        return IssuedKey(key=key, record=record)

    async def revoke_key(self, principal: Principal, key_id: str) -> bool:
        """吊销本租户的一把 API key。"""
        tenant_id = principal.require_tenant_admin()
        revoked = await self.store.revoke_api_key(tenant_id, key_id, at=self._now())
        if revoked:
            await self.audit.control(principal, tenant_id, "api_key_revoked", {"key_id": key_id})
        return revoked

    # --- 密钥 ---

    async def put_secret(self, principal: Principal, name: str, value: str) -> None:
        """写入或覆盖一条密钥。审计里只记名字；平台自管的保留名（如 IM 回调签名密钥）不许经这里改。"""
        tenant_id = principal.require_tenant_admin()
        refuse_reserved_secret(name)
        await self.vault.put(tenant_id, name, value, actor=principal.actor)
        await self.audit.control(principal, tenant_id, "secret_written", {"name": name})

    async def delete_secret(self, principal: Principal, name: str) -> bool:
        """删除一条密钥；平台自管的保留名不许经这里删。"""
        tenant_id = principal.require_tenant_admin()
        refuse_reserved_secret(name)
        deleted = await self.vault.delete(tenant_id, name)
        if deleted:
            await self.audit.control(principal, tenant_id, "secret_deleted", {"name": name})
        return deleted


__all__ = ["ROOT_PRINCIPAL", "IssuedKey", "Platform"]
