"""组合模块 ``agenda``：事务（L4）：事项、待办、日程、提醒、承诺与邀请草稿。

交出 ``AgendaApi``（``AgendaService``）；登记全部命令与查询（「更多」的事项、待办、日程、提醒四栏）；
登记到点处理器（订阅 ``workflow.TimerFired``：提醒、承诺、同步重试）。用到的端口都 ``require``，
在处理函数里第一次用时才取（命令总线在收尾时才造，所以经 ``composer.port`` 取，不 ``require``）。
配置取 ``v1.agenda``。事务全用通用文档存储，不声明迁移集合。
"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import cache
from typing import TYPE_CHECKING, cast

from server.contexts.agenda.api import AgendaApi
from server.contexts.agenda.application.ports import AgendaPorts
from server.contexts.agenda.application.service import AgendaService
from server.contexts.agenda.application.wiring import (
    TIMER_HANDLER,
    command_specs,
    query_specs,
    timer_router,
)
from server.kernel.commands import CommandBus
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.gate.ports import UndoRegistry
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.agenda import AgendaSection


def _now() -> datetime:
    """生产里的当前时间（UTC）。"""
    return datetime.now(UTC)


def compose(composer: Composer) -> None:
    """把事务接进组合根。"""
    settings = cast("AgendaSection", composer.config_section("agenda"))
    storage = composer.require(Storage)
    undo = composer.require(UndoRegistry)
    scheduler = composer.require(Scheduler)
    notifier = composer.require(Notifier)
    sources = composer.require(SourceDirectory)
    profiles = composer.require(OwnerProfiles)
    issuer = composer.require(ScopeIssuer)

    @cache
    def ports() -> AgendaPorts:
        """第一次用时从组合根取齐端口，之后用缓存。"""
        return AgendaPorts(
            storage=storage.get(), bus=cast("CommandBus", composer.port(CommandBus)),
            undo=undo.get(), scheduler=scheduler.get(), notifier=notifier.get(),
            sources=sources.get(), profiles=profiles.get(), issuer=issuer.get(), clock=_now,
            settings=settings)

    for spec in command_specs(ports):
        composer.register_command(spec)
    for query in query_specs(ports):
        composer.register_query(query)
    composer.on_event("workflow.TimerFired", timer_router(ports).handle, TIMER_HANDLER)
    composer.provide(AgendaApi, AgendaService(ports))
