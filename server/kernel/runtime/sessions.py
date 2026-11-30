"""会话管理：建会话、发消息、取事件流、送回审批结果、关闭。

一个会话对应内核线程，由一个平台实例持有期限租约；续期失败或持有者崩溃后，其他实例可接手。
会话主存由state配置选择：local只适合单实例；postgres允许各实例以独立数据目录访问共享存储。
解包、装配和续接历史期间无人续期；接手前及放入本实例前都核验持有权，并采用最新会话记录。
核验失败丢弃新引擎，不读写别人的租约；中途到期过即使后来续上也失败，见leases模块。
已知限制：
- 续期与空闲会话、运行时回收在同一维护循环串行执行，实际间隔为租约三分之一加维护耗时。
  若维护超过剩余期限，持有者可能尚在写入时租约已经到期。
- 各实例以自己的墙钟比较租约，依赖NTP；时钟偏差超过剩余期限时可能误判他人租约过期。
  旧持有者下一次续期察觉失败前，两边可能短暂同时写入。
- 存储层没有fencing；会话主存不核验租约，单写者依赖持有者及时察觉并停写。
- 停止生成不拿会话锁；准备中的会话尚未登记时取消返回空列表，随后开始的轮次不受影响。
  前提是非审计模式的submit与在途登记之间不让出，见_submit。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

import taifeng

from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    LeaseInterruptedError,
    QuotaExceededError,
    RuntimeUnavailableError,
)
from server.kernel.gate.gate_audit import RejectionAudit
from server.kernel.gate.receipt_watch import ReceiptWatch, ReplayedTurn
from server.kernel.ids import new_id
from server.kernel.runtime.cancellation import (
    CancellationRequest,
    Preparation,
    cancel_in_flight,
    pick_targets,
)
from server.kernel.runtime.events import EngineEventHub, SubmissionIndex, TurnStream
from server.kernel.runtime.leases import SessionKey, SessionLeases
from server.kernel.runtime.ownership import SessionOwnership, require_active
from server.kernel.runtime.session_history import (
    pending_requests,
    replay_turn,
    resume_suspension_threads,
    resume_thread_id,
)
from server.kernel.runtime.session_metadata import validate_metadata
from server.kernel.runtime.session_requests import (
    check_request,
    require_task_executor,
    scope_for,
    stable_session_id,
)
from server.kernel.runtime.source_lifecycle import release_idle, release_revoked
from server.kernel.storage.controlplane.models import SessionRecord

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.organization.shared_matters.context_guard import SharedContexts
    from server.contexts.workshop.capabilities.admission import CapabilityAdmission
    from server.kernel.audit import AuditLog
    from server.kernel.gate.resolutions import ResolutionWatch
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.owner.tenancy import Principal
    from server.kernel.plugins.packages import PackageRegistry
    from server.kernel.quota import QuotaGuard
    from server.kernel.runtime.assembler import RuntimeAssembler, TenantRuntime
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.telemetry.metrics import PlatformMetrics
    from server.kernel.telemetry.transcripts.recorder import TranscriptSinkConfig

logger = logging.getLogger(__name__)

MAX_MESSAGE_CHARS = 200_000


@dataclass
class _LiveSession:
    """本实例正持有的一个会话。"""

    record: SessionRecord
    runtime: TenantRuntime
    engine: taifeng.AgentEngine
    hub: EngineEventHub
    last_used: float = 0.0
    in_flight: set[str] = field(default_factory=set)

    @property
    def idle(self) -> bool:
        """是否没有进行中的对话。"""
        return not self.in_flight


@dataclass(frozen=True)
class Turn:
    """已提交的一轮对话。"""

    session_id: str
    submission_id: str
    stream: TurnStream


class SessionManager:
    """会话管理。"""

    def __init__(
        self,
        *,
        store: ControlPlaneStore,
        users: IdentityStore,
        packages: PackageRegistry,
        runtimes: RuntimeAssembler,
        quota: QuotaGuard,
        audit: AuditLog,
        submissions: SubmissionIndex,
        metrics: PlatformMetrics,
        instance_id: str,
        lease_seconds: float = 60.0,
        transcript_sink: TranscriptSinkConfig | None = None,
        now: Callable[[], float] = time.time,
    ) -> None:
        """
        Args:
            store: 控制面存储。
            users: 身份存储：会话主人的状态（可见性与主人停用见 ``ownership``），按员工的用量。
            packages: 业务包登记处。
            runtimes: 运行时组装器。
            quota: 配额检查。
            audit: 审计写入口。
            submissions: submission → 会话的对照表。
            metrics: 平台指标，交给事件枢纽与拒绝补记打点。
            instance_id: 本实例的标识，写进租约。
            lease_seconds: 租约时长。续期间隔取它的三分之一。
            now: 取当前时间的函数，测试时可替换。
        """
        self._store = store
        self._users = users
        self._ownership = SessionOwnership(store, users)
        self._packages = packages
        self._runtimes = runtimes
        self._quota = quota
        self._audit = audit
        self._metrics = metrics
        self._rejections = RejectionAudit(
            store=store, audit=audit, on_failure=metrics.backfill_failed
        )
        self._submissions = submissions
        self._leases = SessionLeases(
            store, instance_id=instance_id, lease_seconds=lease_seconds, now=now
        )
        self._now = now
        self._transcript_sink = transcript_sink
        self._live: dict[SessionKey, _LiveSession] = {}
        self._locks: WeakValueDictionary[SessionKey, asyncio.Lock] = WeakValueDictionary()
        self._heartbeat: asyncio.Task[None] | None = None
        self._draining = False
        self._routing: dict[str, int] = {}
        self._receipt_tasks: set[asyncio.Task[None]] = set()
        # 能力受理与续跑复核（R4-B1）；平台装配后注入，未注入时不做能力治理（单元测试与旧装配）
        self.admission: CapabilityAdmission | None = None
        self._preparations: dict[SessionKey, set[Preparation]] = {}

    def stop_accepting(self) -> None:
        """同步关闭计算入口，持有权丢失时不能继续受理。"""
        self._draining = True
        for preparations in self._preparations.values():
            for intent in preparations:
                intent.cancelled = True

    async def start(self) -> None:
        """启动租约续期。"""
        if self._heartbeat is None:
            self._heartbeat = asyncio.ensure_future(self._renew_leases())

    def bind_sources(self, contexts: SharedContexts) -> None:
        """固定正文和继续会话的来源检查，管理元数据仍遵守原有可见范围。"""
        self._ownership.bind_sources(contexts)

    async def create(
        self,
        principal: Principal,
        *,
        package: str,
        version: str | None = None,
        entry: str | None = None,
        metadata: dict[str, str] | None = None,
        request_id: str | None = None,
        work_task_id: str | None = None,
        evaluation_id: str | None = None,
    ) -> SessionRecord:
        """新建会话。版本在此钉死：之后业务包切换生效版本不影响这个会话。

        ``evaluation_id`` 只由能力评测内部传入（R4-C0）：按评测固定的修订建会话并写评测绑定。
        """
        tenant_id = principal.require_tenant()
        labels = validate_metadata(metadata)
        stable_id = None
        if request_id is not None:
            if (
                not request_id.strip()
                or len(request_id) > 128
                or not principal.user_id
                or not version
                or not entry
            ):
                raise InvalidRequestError("幂等会话需要员工、明确版本、入口和有效请求标识")
            stable_id = stable_session_id(principal, request_id)
            existing = await self._request_session(
                principal, stable_id, package, version, entry, labels, work_task_id
            )
            if existing is not None:
                return existing
        decision = None
        if evaluation_id is not None:
            if self.admission is None:
                raise InvalidRequestError("评测会话需要能力治理")
            version, entry = await self.admission.evaluation_target(principal, evaluation_id, package, entry)
        elif self.admission is not None and work_task_id is None:
            # 纳管包的新会话一律经能力决策；显式版本须等于决策版本。任务承载的会话由任务绑定治理
            decision = await self.admission.admit(principal, package, entry, version)
            if decision is not None:
                version, entry = decision.package_version, decision.entry
        await self._quota.check_new_session(tenant_id)
        resolved = await self._packages.resolve(tenant_id, package, version)
        entries = resolved.manifest.spec.skills.entries
        chosen = entry or entries[0]
        if chosen not in entries:
            raise InvalidRequestError(
                f"{chosen!r} 不是业务包 {package!r} 的入口；可选：{', '.join(entries)}"
            )
        now = self._now()
        record = SessionRecord(
            session_id=stable_id or new_id("ses"),
            tenant_id=tenant_id,
            package=resolved.record.name,
            version=resolved.record.version,
            entry=chosen,
            created_at=now,
            updated_at=now,
            created_by=principal.actor,
            metadata=labels,
            user_id=principal.user_id,
            work_task_id=work_task_id,
            contains_external_input=principal.user_id is not None or work_task_id is not None,
        )
        try:
            await self._store.create_session(record)
        except ConflictError:
            if stable_id is None:
                raise
            existing = await self._request_session(
                principal, stable_id, package, version, entry, labels, work_task_id
            )
            if existing is None:
                raise
            return existing
        if decision is not None:
            assert self.admission is not None
            await self.admission.bind(principal, "session", record.session_id, decision)
        elif evaluation_id is not None:
            assert self.admission is not None
            await self.admission.bind_evaluation(principal, record.session_id, evaluation_id)
        await self._audit.control(
            principal,
            tenant_id,
            "session_created",
            {
                "package": record.package,
                "version": record.version,
                "entry": record.entry,
                "metadata": labels,
            },
            session=record,
        )
        return record

    async def _capability_guard(self, record: SessionRecord) -> None:
        """续聊与批准后继续：纳管包对照调用绑定复核当前资格（任务承载的会话对照任务绑定）。"""
        if self.admission is None:
            return
        if record.work_task_id is not None:
            await self.admission.check(record.tenant_id, record.package, "task", record.work_task_id)
        else:
            await self.admission.check(record.tenant_id, record.package, "session", record.session_id)

    async def request_session(self, principal: Principal, request_id: str) -> SessionRecord | None:
        """查询该员工请求已创建的会话，供崩溃恢复判断副作用。"""
        record = await self._store.get_session(principal.require_tenant(), stable_session_id(principal, request_id))
        return await self.get(principal, record.session_id) if record is not None else None

    async def _request_session(
        self,
        principal: Principal,
        session_id: str,
        package: str,
        version: str | None,
        entry: str | None,
        metadata: dict[str, str],
        work_task_id: str | None = None,
    ) -> SessionRecord | None:
        """稳定会话标识仍核对本人及原版本入口，不能改请求重定向。"""
        record = await self._store.get_session(principal.require_tenant(), session_id)
        if record is None:
            return None
        check_request(record, principal, package, version, entry, metadata, work_task_id)
        return await self.get(principal, session_id)

    async def get(self, principal: Principal, session_id: str) -> SessionRecord:
        """取会话。别的租户的、调用者看不见的（见 ``ownership``），都按不存在处理。"""
        return await self._ownership.visible(principal, session_id)

    async def content(self, principal: Principal, session_id: str) -> SessionRecord:
        """读取本人可访问的内容会话，不授予管理员隐式正文权限。"""
        return await self._ownership.content(principal, session_id)

    async def list_sessions(
        self,
        principal: Principal,
        *,
        status: str | None = None,
        mine: bool = False,
        limit: int = 50,
    ) -> list[SessionRecord]:
        """列出调用者看得见的会话；``mine`` 只看自己的（含义见 ``ownership``）。"""
        return await self._ownership.list_sessions(principal, status=status, mine=mine, limit=limit)

    async def _open(self, record: SessionRecord) -> _LiveSession:
        """取得会话的持有权并准备好引擎。同一个会话的并发请求只准备一次。"""
        key = (record.tenant_id, record.session_id)
        async with self._lock_for(key):
            return await self._open_locked(record)

    async def _open_locked(self, record: SessionRecord) -> _LiveSession:
        """在已持有会话锁的情况下返回或准备活跃引擎，并刷新最近使用时间。"""
        key = (record.tenant_id, record.session_id)
        live = self._live.get(key)
        if live is not None:
            live.last_used = self._now()
            return live
        held = await self._leases.hold(record)
        try:
            live = await self._start_engine(held)
        except BaseException:
            await self._let_go(held)
            raise
        try:
            # 准备引擎期间没人续期，租约可能已经过期、被别人拿走：放进来之前再确认一次
            live.record = await self._bind_thread(live, await self._leases.confirm(live.record))
        except BaseException:
            await self._retire(live)
            raise
        self._live[key] = live
        return live

    def _lock_for(self, key: SessionKey) -> asyncio.Lock:
        """一个会话的锁：准备引擎、放进或移出本实例，同一会话同一时刻只做一件。"""
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def _bind_thread(self, live: _LiveSession, fresh: SessionRecord) -> SessionRecord:
        """确认持有之后，才把引擎的线程登记到会话上（避免拿过期租约改写别人的线程）。

        Args:
            live: 刚准备好的会话。
            fresh: 刚才确认持有时拿到的最新会话记录。
        """
        require_active(fresh)
        thread_id = live.engine.thread_id
        if fresh.thread_id not in (None, thread_id):
            raise LeaseInterruptedError(f"会话 {fresh.session_id!r} 在准备期间换了线程，请重试")
        if fresh.thread_id is None:
            fresh = await self._store.update_session(
                fresh.tenant_id, fresh.session_id, at=self._now(), thread_id=thread_id
            )
        self._submissions.register_thread(thread_id, fresh.session_id, fresh.user_id)
        return fresh

    async def _retire(self, live: _LiveSession) -> None:
        """收尾一个已经不在本实例里接单的会话：放掉引擎、关事件枢纽、放弃租约。

        尽力而为：某一步失败只记日志、接着做下一步，不抛出——调用方要么正在处理让它被
        丢掉的那个异常，要么已经认定持有权丢了，收尾失败不改变这一结论（租约到期自然失效）。
        """
        record = live.record
        steps: list[tuple[str, Callable[[], Awaitable[object]]]] = [
            ("引擎", lambda: live.runtime.pool.release(record.session_id, force=True)),
            ("事件枢纽", live.hub.close),
            ("租约", lambda: self._leases.release(record)),
        ]
        for name, step in steps:
            try:
                await step()
            except Exception:
                logger.exception("收尾会话 %s 时%s没有关好", record.session_id, name)

    async def _let_go(self, record: SessionRecord) -> None:
        """放弃租约。失败只记日志（租约到期自然失效），不盖住调用方正在处理的异常。"""
        try:
            await self._leases.release(record)
        except Exception:
            logger.exception("放弃会话 %s 的租约失败，等它到期", record.session_id)

    async def _start_engine(self, held: SessionRecord) -> _LiveSession:
        """创建（或从存储里续接）引擎，并接上事件枢纽。线程在确认持有之后才登记到会话上。

        Args:
            held: 取得持有权时拿到的会话记录。
        """
        package = await self._packages.resolve(held.tenant_id, held.package, held.version)
        runtime = await self._runtimes.get(package, scope_for(held), contains_external_input=held.contains_external_input)
        # 组装运行时可能比租约还久：续接（可能回填悬空的工具调用、写进存储）之前先确认持有，
        # 并改用最新记录——这期间别的实例可能接手过（建了线程）或关闭了会话
        record = await self._leases.confirm(held)
        require_active(record)
        engine = await runtime.pool.get_or_create(
            session_id=record.session_id,
            entry_skill_id=record.entry,
            resume_thread_id=record.thread_id,
        )
        key = (record.tenant_id, record.session_id)

        def turn_ended(submission_id: str) -> None:
            """一轮结束：不再算在途，并把这一刻记为最近活动。"""
            live = self._live.get(key)
            if live is not None:
                live.in_flight.discard(submission_id)
                live.last_used = self._now()

        try:
            hub = EngineEventHub(
                engine,
                tenant_id=record.tenant_id, session_id=record.session_id,
                audit=self._audit,
                store=self._store,
                metrics=self._metrics,
                capture_requests=self._runtimes.defaults.capture_requests,
                tracing=self._runtimes.defaults.trace_wiring,
                on_turn_end=turn_ended,
                user_id=record.user_id,
                users=self._users,
                transcript_sink=self._transcript_sink,
                transcript_kind="work_task" if record.work_task_id is not None else "artisan",
            )
            await hub.start()
        except BaseException:
            # 引擎已经在池里了：接不上事件枢纽就把它放掉，免得留一个没人管的引擎
            try:
                await runtime.pool.release(record.session_id, force=True)
            except Exception:
                logger.exception("释放会话 %s 的引擎失败", record.session_id)
            raise
        return _LiveSession(
            record=record, runtime=runtime, engine=engine, hub=hub, last_used=self._now()
        )

    async def _active(self, principal: Principal, session_id: str) -> _LiveSession:
        """取一个可以继续对话的会话（看得见、没关闭、主人没停用）并打开它。"""
        return await self._open(await self._ownership.writable(principal, session_id))

    def in_flight_turns(self, tenant_id: str | None = None) -> int:
        """本实例上进行中的对话数；给了租户只算该租户的。"""
        lives = (live for key, live in self._live.items() if tenant_id in (None, key[0]))
        routing = sum(n for tenant, n in self._routing.items() if tenant_id in (None, tenant))
        return sum(len(live.in_flight) for live in lives) + routing

    def ordinary_turns(self, tenant_id: str) -> int:
        """后台准入只补普通轮次占用，避免把已持有的任务轮次重复计算。"""
        return sum(len(live.in_flight) for key,live in self._live.items()
            if key[0] == tenant_id and live.record.work_task_id is None) + self._routing.get(tenant_id,0)

    def held_sessions(self) -> int:
        """本实例当前持有（有引擎）的会话数。"""
        return len(self._live)

    async def admit_routing(self, tenant_id: str) -> None:
        """路由采样和业务轮次共用本实例的租户并发额度。"""
        await self._admit_turn(tenant_id)
        self._routing[tenant_id] = self._routing.get(tenant_id, 0) + 1

    def release_routing(self, tenant_id: str) -> None:
        """无让出点释放路由占用，取消和失败也调用。"""
        remaining = self._routing[tenant_id] - 1
        if remaining:
            self._routing[tenant_id] = remaining
        else:
            self._routing.pop(tenant_id)

    async def _admit_turn(self, tenant_id: str) -> None:
        """开始一轮对话前的准入：不在停机中，且未超过租户的并发上限。"""
        if self._draining:
            raise RuntimeUnavailableError("本实例正在停机，请重试其他实例")
        tenant = await self._quota.active_tenant(tenant_id)
        limit = tenant.quota.max_concurrent_turns
        if limit is not None and self.in_flight_turns(tenant_id) >= limit:
            raise QuotaExceededError(f"进行中的对话数已达上限 {limit}，请稍后再试")

    async def _submit(
        self,
        live: _LiveSession,
        op: Any,
        *,
        make_watch: Callable[[str], ResolutionWatch | None] | None = None,
        suspension_threads: frozenset[str] | None = None,
    ) -> Turn:
        """提交一个操作并登记它的事件流（送回审批时连同等内核结论的一方）。

        ``make_watch`` 在提交成功之后才调用（同步、不让出）：等结论的一方只为内核受理了的送回
        而造，提交失败时它什么都不做（不计补记失败）。返回 None 表示没有要等的。
        """
        submission_id = await live.engine.submit(op)
        # 提交与登记之间不能有让出点，否则内核先发出的事件会漏掉
        stream = live.hub.open_stream(submission_id, suspension_threads=suspension_threads)
        watch = make_watch(submission_id) if make_watch is not None else None
        if watch is not None:
            live.hub.watch_resolution(submission_id, watch)
        live.in_flight.add(submission_id)
        live.last_used = self._now()
        self._submissions.register(submission_id, live.record.session_id, live.record.user_id)
        await self._store.update_session(
            live.record.tenant_id, live.record.session_id, at=self._now()
        )
        return Turn(live.record.session_id, submission_id, stream)

    def _begin_preparation(self, record: SessionRecord) -> Preparation:
        """登记准备窗口，不把未提交请求误认为内核在途。"""
        if self._draining:
            raise RuntimeUnavailableError("本实例正在关闭")
        intent = Preparation(task=asyncio.current_task())
        self._preparations.setdefault((record.tenant_id, record.session_id), set()).add(intent)
        return intent

    def _end_preparation(self, record: SessionRecord, intent: Preparation) -> None:
        """清理请求级状态，不积累已结束会话的取消标记。"""
        key = (record.tenant_id, record.session_id)
        self._preparations[key].discard(intent)
        if not self._preparations[key]:
            del self._preparations[key]

    def _check_preparation(self, intent: Preparation) -> None:
        """提交前复核取消及停接单状态。"""
        if intent.cancelled or self._draining:
            raise ConflictError("准备中的对话已取消或平台正在关闭")

    async def send_message(
        self,
        principal: Principal,
        session_id: str,
        text: str,
        *,
        attachments: list[dict[str, Any]] | None = None,
        audit_text: str | None = None,
        work_task_id: str | None = None,
    ) -> Turn:
        """发一条用户消息，开始一轮对话。"""
        if not text.strip():
            raise InvalidRequestError("消息不能为空")
        if len(text) > MAX_MESSAGE_CHARS:
            raise InvalidRequestError(f"消息超过 {MAX_MESSAGE_CHARS} 个字符")
        await self._quota.check_new_turn(principal.require_tenant())
        await self._admit_turn(principal.require_tenant())
        record = await self._ownership.writable(principal, session_id)
        require_task_executor(record, work_task_id)
        await self._capability_guard(record)
        intent = self._begin_preparation(record)
        try:
            async with self._lock_for((record.tenant_id, session_id)):
                live = await self._open_locked(record)
                await self._ownership.writable(principal, session_id)
                self._check_preparation(intent)
                turn = await self._submit(live, taifeng.UserMessage(text=text, attachments=attachments or []))
            # 用户说了什么不在内核事件里，审计要有它才完整（超长部分会被截断）
            await self._audit.control(
                principal,
                live.record.tenant_id,
                "message_sent",
                {
                    "submission_id": turn.submission_id,
                    "text": text if audit_text is None else audit_text,
                },
                session=live.record,
            )
            return turn
        finally:
            self._end_preparation(record, intent)

    def _track_receipt(self, work: Awaitable[None]) -> None:
        """保存结算任务的强引用，关闭时等待，异常明确记录。"""
        task = asyncio.ensure_future(work)
        self._receipt_tasks.add(task)
        def settled(done: asyncio.Task[None]) -> None:
            """移除已结束的回执任务，记录真实结算异常。"""
            self._receipt_tasks.discard(done)
            if not done.cancelled() and done.exception() is not None:
                logger.error("审批回执结算失败", exc_info=done.exception())
        task.add_done_callback(settled)

    async def resume(
        self, principal: Principal, session_id: str, resolutions: dict[str, Any], *,
        work_task_id: str | None = None,
    ) -> Turn | ReplayedTurn:
        """持久认领决定；重复请求回放原提交，不重新批准工具。"""
        if not resolutions:
            raise InvalidRequestError("resolutions 不能为空")
        record = await self._ownership.writable(principal, session_id)
        require_task_executor(record, work_task_id)
        await self._capability_guard(record)
        from server.kernel.gate.task_recovery_guard import require_safe_resume

        await require_safe_resume(self._store, record, resolutions)
        receipts = self._store.operation_receipts
        intent = self._begin_preparation(record)
        receipt = None
        may_have_submitted = False
        try:
            receipt = await receipts.claim(record.tenant_id, session_id, resolutions, at=self._now())
            if receipt.replay:
                assert receipt.submission_id is not None
                events = await replay_turn(self._store, record.tenant_id, session_id, receipt.submission_id)
                return ReplayedTurn(session_id, receipt.submission_id, events)
            await self._admit_turn(principal.require_tenant())
            rejected = await self._rejections.prepare(record.tenant_id, session_id, resolutions, user_id=record.user_id)
            async with self._lock_for((record.tenant_id, session_id)):
                live = await self._open_locked(record)
                await self._ownership.writable(principal, session_id)
                self._check_preparation(intent)
                target = await resume_thread_id(self._store, record.tenant_id, session_id,
                                                resolutions, live.engine.thread_id)
                ancestors = await resume_suspension_threads(self._store, record.tenant_id,
                                                           session_id, target, live.engine.thread_id)
                may_have_submitted = True
                turn = await self._submit(live,
                    taifeng.Resume(thread_id=target, resolutions=resolutions), suspension_threads=ancestors,
                    make_watch=lambda submission: ReceiptWatch(receipts, record, receipt.operation_id,
                        submission, self._rejections.watch(rejected, live.runtime.connectors.describe),
                        self._track_receipt, self._now, frozenset(resolutions)))
            await receipts.submitted(record.tenant_id, receipt.operation_id, turn.submission_id, at=self._now())
            await self._audit.control(principal, record.tenant_id, "suspension_resolved_by",
                {"submission_id": turn.submission_id,
                 "decisions": {key: value.get("granted") if isinstance(value, dict) else None
                               for key, value in resolutions.items()}}, session=record)
            return turn
        except BaseException:
            if receipt is not None and not receipt.replay:
                if may_have_submitted:
                    await receipts.settle(record.tenant_id, receipt.operation_id, "outcome_unknown", None, at=self._now())
                else:
                    await receipts.release(record.tenant_id, receipt.operation_id)
            raise
        finally:
            self._end_preparation(record, intent)

    async def cancel(
        self, principal: Principal, session_id: str, submission_id: str | None = None
    ) -> list[str]:
        """停止生成：取消会话里在途的对话，返回提交了取消的 submission。

        只管在途、且内核已受理的对话（为什么要等受理见 ``cancellation`` 模块）。挂起等审批的
        那一轮已不在途，拒绝仍走 ``resume``。本实例没持有会话时不为了取消去打开引擎：别的
        实例持有着就抛 ``SessionBusyError``（带持有者），否则这里没有在途对话。

        Args:
            submission_id: 只停这一轮；省略则停全部在途的。给了但不在途抛
                ``InvalidRequestError``。
        """
        record = await self.get(principal, session_id)
        key = (record.tenant_id, session_id)
        preparations = self._preparations.get(key, set())
        preparing = bool(preparations) and submission_id is None
        if preparing:
            for intent in preparations:
                intent.cancelled = True
        live = self._live.get(key)
        if live is None:
            self._leases.ensure_not_held_elsewhere(record)
            return CancellationRequest(pick_targets((), submission_id), preparing=preparing)
        async with self._lock_for(key):
            targets = await cancel_in_flight(live.engine, live.in_flight, submission_id)
        if isinstance(targets, CancellationRequest):
            targets.preparing_cancelled = preparing
        if targets:
            await self._audit.control(
                principal,
                record.tenant_id,
                "turn_cancel_requested",
                {"submission_ids": targets},
                session=record,
            )
        return targets

    async def pending(self, principal: Principal, session_id: str) -> list[dict[str, Any]]:
        """会话当前等待处理的审批或表单请求。

        以审计为准（各实例共享）：最近一次挂起里的请求，减去之后已经核销或到期的。
        """
        record = await self.content(principal, session_id)
        result = await pending_requests(self._store, record.tenant_id, session_id)
        await self.content(principal, session_id)
        return result

    async def replay(
        self, principal: Principal, session_id: str, submission_id: str, *, after_seq: int = -1
    ) -> list[dict[str, Any]]:
        """回放一轮对话已经记入审计的事件（流式增量除外；回复全文在 ``turn_text`` 里）。"""
        record = await self.content(principal, session_id)
        result = await replay_turn(
            self._store, record.tenant_id, session_id, submission_id, after_seq=after_seq
        )
        await self.content(principal, session_id)
        return result

    async def _detach(self, key: SessionKey, *, force: bool) -> bool:
        """释放本实例对会话的持有：关引擎、写完审计、放弃租约。调用方须持有该会话的锁。

        ``force=False``（空闲释放）先核对、再移除：内核因为还有后台子任务而拒绝释放引擎时
        什么都不动，返回 False，下一轮再试。``force=True``（持有权丢了、关闭会话、停机）
        先从本实例移除、立即停止接单，再尽力收尾，收尾失败只记日志。
        """
        live = self._live.get(key)
        if live is None:
            return False
        if not force:
            await live.runtime.pool.release(live.record.session_id, force=False)
            if live.record.session_id in live.runtime.pool.introspect():
                return False
        del self._live[key]
        await self._retire(live)
        return True

    async def release_task_runtime(self, tenant: str, user: str, session_id: str, task_id: str,
                                   *, close_session: bool = False) -> None:
        """内部托管者按固定关联退出；资源已收回的最终执行同时释放活动会话额度。"""
        record = await self._store.get_session(tenant, session_id)
        if record is None or record.user_id != user or record.work_task_id != task_id:
            raise ConflictError("任务与会话执行关联不匹配")
        key = tenant, session_id
        async with self._lock_for(key):
            await self._detach(key, force=True)
            if close_session and record.status == 'active':
                fresh = await self._store.get_session(tenant, session_id)
                if fresh is None or fresh.owner is not None:
                    raise ConflictError('任务执行尚未释放会话持有权')
                await self._store.update_session(tenant, session_id, at=self._now(), status='closed')

    async def recover_task_lease(self, tenant: str, user: str, session_id: str, task_id: str,
                                 previous_owner: str) -> None:
        """独占重启且已停旧容器后，释放固定任务旧租约，绝不接管其他会话。"""
        record = await self._store.get_session(tenant, session_id)
        if record is None or record.user_id != user or record.work_task_id != task_id:
            raise ConflictError('恢复任务与会话关联不匹配')
        if record.owner is None:
            return
        if record.owner != previous_owner:
            raise ConflictError('任务会话已由其他执行者持有，请人工核查')
        if not await self._store.release_lease(tenant, session_id, owner=previous_owner):
            raise ConflictError('任务旧租约在恢复中发生变化')

    async def release_idle(self) -> list[str]:
        """释放空闲引擎并返回会话编号；会话保持活动，下次从持久历史续接。"""
        return await release_idle(self)

    async def maintain(self) -> None:
        """一次维护：续期、释放空闲会话、回收空闲运行时。"""
        await self._renew_leases_once()
        await release_revoked(self)
        await self.release_idle()
        await self._runtimes.evict_idle()

    async def close(self, principal: Principal, session_id: str) -> SessionRecord:
        """关闭会话。正在进行的对话会被取消。关闭后不能再发消息。"""
        record = await self.get(principal, session_id)
        if record.status == "closed":
            return record
        key = (record.tenant_id, session_id)
        async with self._lock_for(key):
            await self._detach(key, force=True)
            closed = await self._store.update_session(
                record.tenant_id, session_id, at=self._now(), status="closed"
            )
        await self._audit.control(principal, record.tenant_id, "session_closed", session=closed)
        return closed

    async def _renew_leases_once(self) -> None:
        """给本实例持有的会话续期。续期失败说明持有权已经丢了，立即放手（续期失败已记日志）。"""
        for key in await self._leases.renew(list(self._live)):
            async with self._lock_for(key):
                await self._detach(key, force=True)

    async def _renew_leases(self) -> None:
        """定期维护：续期、释放空闲会话、回收空闲运行时。"""
        while True:
            await asyncio.sleep(self._leases.lease_seconds / 3)
            try:
                await self.maintain()
            except Exception:
                logger.exception("会话维护失败")

    async def drain(self, timeout_seconds: float) -> int:
        """停止接受新的对话，等在途对话结束（最多等这么久），返回到期时仍在途的对话数。"""
        self._draining = True
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while self.in_flight_turns() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.1)
        return self.in_flight_turns()

    async def shutdown(self, *, drain_seconds: float = 0.0) -> None:
        """停止续期，释放本实例持有的全部会话。会话本身保持活动状态，可由别的实例接手。

        Args:
            drain_seconds: 释放之前给在途对话多少时间跑完；0 表示立即释放（在途对话被取消）。
        """
        if drain_seconds > 0:
            remaining = await self.drain(drain_seconds)
            if remaining:
                logger.warning(
                    "停机等待 %.0f 秒后仍有 %d 轮对话在途，将被取消", drain_seconds, remaining
                )
        self.stop_accepting()
        # 准备窗口尚未进入 _live，必须在释放运行时与实例锁之前回收这些请求。
        current = asyncio.current_task()
        preparing = {intent.task for intents in self._preparations.values() for intent in intents
                     if intent.task is not None and intent.task is not current}
        for task in preparing:
            task.cancel()
        if preparing:
            await asyncio.gather(*preparing, return_exceptions=True)
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._heartbeat
            self._heartbeat = None
        for key in list(self._live):
            # 收尾是尽力而为，失败已在里面记日志；一个会话收不干净不影响释放其他会话
            async with self._lock_for(key):
                await self._detach(key, force=True)
        if self._receipt_tasks:
            await asyncio.gather(*self._receipt_tasks, return_exceptions=True)


__all__ = ["MAX_MESSAGE_CHARS", "SessionManager", "Turn"]
