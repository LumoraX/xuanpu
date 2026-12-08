"""组合模块 ``events``：事件骨干与委托（L3）：分发器、SSE、概览与舞台。

资源按顺序打开：``events.dispatcher``（持久分发器，不交端口，登记经 ``HandlerRelay`` 转交）→
``events.stream``（SSE 订阅，交出 ``EventSubscriber``）→ ``workflow.scheduler``（持久定时，交出
``Scheduler``）→ ``steward.commission``（委托服务，交出 ``CommissionApi``，要用已打开的定时）。
分发器与定时器各有一个常驻工作者。在线状态是纯内存的，同步交出。

分发的寿命就是分发器工作者的寿命：资源只造分发器、把中继记下的登记转交给它，不挂提交提示；
工作者 ``run()`` 才挂提示并先对账一遍（资源打开到工作者启动之间提交的事件由这次对账补上），
停机时组合根先取消工作者，``run()`` 退出前收掉在送的处理，之后才倒序关资源。

通知投影要的三种 ``notify.*`` 事件都已登记才订阅；否则不订阅、记一条 WARNING，概览的通知块
报 ``unavailable``。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.agenda.api import AgendaApi
from server.contexts.experience.forms import OverviewParams, StageParams
from server.contexts.experience.overview.notifications import (
    NOTIFICATIONS_HANDLER,
    NOTIFY_TYPES,
    NotificationProjection,
)
from server.contexts.experience.overview.service import OverviewService
from server.contexts.experience.stage.service import StageService, load_stage_world
from server.contexts.governance.api import GovernanceApi
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.steward.commission.application.commands import commission_commands
from server.contexts.steward.commission.application.overdue import OVERDUE_HANDLER, OverdueHandler
from server.contexts.steward.commission.application.service import CommissionService
from server.kernel.commands import CommandBus, QuerySpec
from server.kernel.events.dispatcher import DurableDispatcher
from server.kernel.events.ports import (
    EventHandlerRegistry,
    EventReader,
    EventSubscriber,
    PresenceTracker,
)
from server.kernel.events.presence import StreamPresence
from server.kernel.events.registry import UnknownEventType, registered
from server.kernel.events.subscriber import StreamSubscriber
from server.kernel.gate.ports import UndoRegistry
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from server.kernel.workflow.scheduler import DurableScheduler

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from datetime import datetime

    Handler = Callable[["EventEnvelope"], Awaitable[None]]

    from pydantic import BaseModel

    from server.composition import Composer, Lazy
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.events import EventsSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.memory import EventSource
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

OVERVIEW_QUERY = "experience.overview"
STAGE_QUERY = "experience.stage"
TIMER_FIRED = "workflow.TimerFired"


@dataclass
class _Holder:
    """资源打开后填入的具体实例；用在打开之前抛 ``RuntimeError``。"""

    dispatcher: DurableDispatcher | None = None
    scheduler: DurableScheduler | None = None
    commission: CommissionService | None = None

    def need_dispatcher(self) -> DurableDispatcher:
        """取分发器；资源没打开抛错。"""
        if self.dispatcher is None:
            raise RuntimeError("分发器资源（events.dispatcher）还没打开")
        return self.dispatcher

    def need_scheduler(self) -> DurableScheduler:
        """取定时器；资源没打开抛错。"""
        if self.scheduler is None:
            raise RuntimeError("定时资源（workflow.scheduler）还没打开")
        return self.scheduler

    def need_commission(self) -> CommissionService:
        """取委托服务；资源没打开抛错。"""
        if self.commission is None:
            raise RuntimeError("委托资源（steward.commission）还没打开")
        return self.commission


class HandlerRelay:
    """同步交出的 ``EventHandlerRegistry``：分发器要等存储打开才造得出来，登记先记下来。

    组合根在收尾时就把事件处理器登记进来（命令与事件接线不必推迟到运行时，CI 对命令表单的检查
    才在组合阶段生效）；分发器资源打开时 ``bind`` 把记下的全部转交，之后的登记直接转发。
    """

    def __init__(self) -> None:
        """还没有分发器，登记先攒着；全部登记都记下，重新 ``bind`` 时整批重放。"""
        self._all: list[tuple[str, Handler, str]] = []
        self._seen: set[tuple[str, str]] = set()
        self._target: EventHandlerRegistry | None = None

    def on(self, type: str, handler: Handler, *, name: str) -> None:
        """登记处理器，语义与分发器一致：类型没登记抛 ``UnknownEventType``，同名同类型重复抛
        ``ValueError``（组合阶段就报，不等分发器打开）；有分发器就同时转发。"""
        registered(type)
        if (name, type) in self._seen:
            raise ValueError(f"处理器 {name!r} 已登记过事件 {type!r}")
        self._seen.add((name, type))
        self._all.append((type, handler, name))
        if self._target is not None:
            self._target.on(type, handler, name=name)

    def bind(self, target: EventHandlerRegistry) -> None:
        """分发器打开了：把记下的全部登记按原顺序转交；之后的登记直接转发。"""
        for type, handler, name in self._all:
            target.on(type, handler, name=name)
        self._target = target

    def unbind(self) -> None:
        """分发器关了：之后的登记只记下，不再转发。"""
        self._target = None


def _notify_types_registered() -> bool:
    """通知投影要的事件类型是否都已登记（L11 的 ``events.py`` 没到位时为否）。"""
    for name in NOTIFY_TYPES:
        try:
            registered(name)
        except UnknownEventType:
            return False
    return True


def compose(composer: Composer) -> None:
    """接上分发器、事件流、定时、委托，以及概览与舞台的查询。"""
    section = cast("EventsSection", composer.config_section("events"))
    storage = composer.require(Storage)
    reader = composer.require(EventReader)
    issuer = composer.require(ScopeIssuer)
    agenda = composer.require(AgendaApi)
    governance = composer.require(GovernanceApi)
    profiles = composer.require(OwnerProfiles)
    undo = composer.require(UndoRegistry)
    scheduler_port = composer.require(Scheduler)
    now = clock_of(composer)
    holder = _Holder()
    relay = HandlerRelay()

    composer.provide(EventHandlerRegistry, relay)
    composer.provide(PresenceTracker,
                     StreamPresence(now=now, grace_seconds=section.presence_grace_seconds))
    _add_resources(composer, section, holder, relay, storage, reader, issuer, scheduler_port)
    composer.add_worker("events.dispatcher", lambda: holder.need_dispatcher().run())
    composer.add_worker("workflow.scheduler", lambda: holder.need_scheduler().run())

    commands, queries = commission_commands(holder.need_commission, undo.get)
    for spec in commands:
        composer.register_command(spec)
    for query in queries:
        composer.register_query(query)
    composer.on_event(TIMER_FIRED, _overdue(storage, issuer, now), OVERDUE_HANDLER)
    projection = _notifications(composer, storage, issuer)
    overview = OverviewService(
        agenda=agenda.get, governance=governance.get,
        commissions=lambda: cast("CommissionApi", holder.need_commission()),
        notifications=projection, notifications_limit=section.overview_notifications_limit)
    bus = lambda: cast("CommandBus", composer.port(CommandBus))  # noqa: E731
    stage = StageService(
        reader.get, profiles.get, recent=section.stage_recent,
        world_loader=lambda scope: load_stage_world(scope, agenda=agenda.get, bus=bus, clock=now))
    _register_queries(composer, overview, stage)


def _overdue(storage: Lazy[Storage], issuer: Lazy[ScopeIssuer],
             now: Callable[[], datetime]) -> Callable[[EventEnvelope], Awaitable[None]]:
    """超期处理器：端口在资源打开后才有，所以第一次触发时才造 ``OverdueHandler``。"""

    async def handle(envelope: EventEnvelope) -> None:
        """转给（按需造出的）超期处理器。"""
        await OverdueHandler(storage.get(), issuer.get(), now=now)(envelope)

    return handle


def _notifications(composer: Composer, storage: Lazy[Storage],
                   issuer: Lazy[ScopeIssuer]) -> NotificationProjection | None:
    """通知三种事件都登记了才订阅并交出投影；否则记一条 WARNING，概览的通知块报不可用。"""
    if not _notify_types_registered():
        logger.warning("通知事件类型（%s）还没全部登记：不订阅通知，概览的通知块报 unavailable",
                       "、".join(NOTIFY_TYPES))
        return None
    projection = NotificationProjection(storage.get, issuer.get)
    for name in NOTIFY_TYPES:
        composer.on_event(name, projection, NOTIFICATIONS_HANDLER)
    return projection


def _add_resources(composer: Composer, section: EventsSection, holder: _Holder,
                   relay: HandlerRelay,
                   storage: Lazy[Storage], reader: Lazy[EventReader],
                   issuer: Lazy[ScopeIssuer], scheduler_port: Lazy[Scheduler]) -> None:
    """按顺序登记四项资源：分发器、事件流、定时、委托（都用组合根的 ``WallClock``）。"""
    now = clock_of(composer)

    @asynccontextmanager
    async def dispatcher(_: ServerConfig) -> AsyncIterator[DurableDispatcher]:
        """分发器：只造实例并转交登记（提交提示由工作者 ``run()`` 挂）；退出时再收一次（幂等）。"""
        d = DurableDispatcher(
            storage.get(), reader.get(), issuer=issuer.get(), now=now,
            page_size=section.dispatcher_page_size, max_parallel=section.dispatcher_max_parallel,
            reconcile_seconds=section.dispatcher_reconcile_seconds,
            tick_seconds=section.scheduler_tick_seconds)
        try:
            relay.bind(d)
            holder.dispatcher = d
            yield d
        finally:
            relay.unbind()
            holder.dispatcher = None
            await d.aclose()

    @asynccontextmanager
    async def stream(_: ServerConfig) -> AsyncIterator[StreamSubscriber]:
        """SSE 订阅：以存储为事件源。"""
        yield StreamSubscriber(
            cast("EventSource", storage.get()),
            idle_poll_seconds=section.stream_idle_poll_seconds,
            page_size=section.dispatcher_page_size,
            gap_grace_seconds=section.stream_gap_grace_seconds)

    @asynccontextmanager
    async def scheduler(_: ServerConfig) -> AsyncIterator[DurableScheduler]:
        """持久定时：退出时让工作者循环返回。"""
        s = DurableScheduler(storage.get(), issuer=issuer.get(), now=now,
                             tick_seconds=section.scheduler_tick_seconds)
        holder.scheduler = s
        try:
            yield s
        finally:
            holder.scheduler = None
            s.close()

    @asynccontextmanager
    async def commission(_: ServerConfig) -> AsyncIterator[CommissionService]:
        """委托服务：用已打开的定时登记超期提醒。"""
        svc = CommissionService(storage.get(), scheduler_port.get(), now=now)
        holder.commission = svc
        try:
            yield svc
        finally:
            holder.commission = None

    composer.add_resource("events.dispatcher", dispatcher)
    composer.add_resource("events.stream", stream, provides=EventSubscriber)
    composer.add_resource("workflow.scheduler", scheduler, provides=Scheduler)
    composer.add_resource("steward.commission", commission, provides=CommissionApi)


def _register_queries(composer: Composer, overview: OverviewService, stage: StageService) -> None:
    """登记 ``experience.overview`` 与 ``experience.stage`` 两条查询。"""

    async def overview_query(scope: Scope, params: BaseModel) -> object:
        """概览。"""
        return await overview.overview(scope)

    async def stage_query(scope: Scope, params: BaseModel) -> object:
        """舞台：``after_seq`` 之后的事件。"""
        if not isinstance(params, StageParams):
            raise TypeError("入参应是 StageParams")
        return await stage.stage(scope, after_seq=params.after_seq)

    composer.register_query(QuerySpec(name=OVERVIEW_QUERY, params_model=OverviewParams,
                                      handler=overview_query))
    composer.register_query(QuerySpec(name=STAGE_QUERY, params_model=StageParams,
                                      handler=stage_query))
