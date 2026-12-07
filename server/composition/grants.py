"""组合模块 ``grants``：第 3 波 N2（长期授权）。段关着时什么都不登记。

段开关是 ``v2.grants.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。生效时：

- 交出 ``GrantsApi`` 与 ``GrantLookup``（同一个 ``GrantsService``；闸门的 R11 经组合根现取它）；
- 登记六条命令、两条查询，与本线四个定时主题的 ``workflow.TimerFired`` 处理器；
- 「哪些命令是 OC」现取命令总线登记表里效应是 ``OUTWARD``、``COMMITMENT`` 的命令（N1 的命令可能在
  本模块之后登记，开工前收口 C3）；
- 认人目录 ``OutboundDirectory`` 由 N1 交出；没接时按称呼建授权抛 ``GrantInvalid``（说清对外渠道没接），
  不悄悄当作认不出；
- 管家侧：登记 ``GrantsExtension`` 与 ``governance.GrantScheduleDue`` 的订阅（定期到点开委托）。

``GrantsApi`` 或 ``GrantLookup`` 已被 ``overrides`` 交出（测试与评测用 ``FakeGrantsApi``）时整段不登记：
覆盖的实现胜出，本线不另建一份写同一集合的服务（两种实现的文档格式不同）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.agenda.api import AgendaApi
from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.api import GrantInvalid, GrantsApi
from server.contexts.governance.grants.application.commands import (
    GrantCommands,
    command_specs,
    query_specs,
)
from server.contexts.governance.grants.application.factory import build_service
from server.contexts.governance.grants.application.timers import (
    HANDLER,
    GrantTimerHandler,
    GrantTimers,
)
from server.contexts.governance.grants.domain.model import GrantLimits
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.steward.extensions import ScheduledTurns, StewardExtension
from server.contexts.steward.grants.extension import GrantsExtension
from server.contexts.steward.grants.schedule import HANDLER as SCHEDULE_HANDLER
from server.contexts.steward.grants.schedule import GrantScheduleRunner
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.gate.ports import EffectClass, GrantLookup, UndoRegistry
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.composition import Composer
    from server.kernel.config_sections.v2_grants import GrantsSection

logger = logging.getLogger(__name__)

_OC = {EffectClass.OUTWARD: "outward", EffectClass.COMMITMENT: "commitment"}


def _catalog(composer: Composer) -> Callable[[], Mapping[str, frozenset[str]]]:
    """现取的 OC 命令目录：命令名 → 它能被哪种授权效应覆盖。"""

    def get() -> Mapping[str, frozenset[str]]:
        """命令登记表里效应是对外、承诺的命令。"""
        return {name: frozenset({_OC[spec.effect]}) for name, spec in composer.commands().items()
                if spec.effect in _OC}

    return get


def _directory(composer: Composer) -> Callable[[], OutboundDirectory]:
    """认人目录的延迟取法；N1 没接时抛 ``GrantInvalid``（按称呼给授权要先连对外渠道）。"""

    def get() -> OutboundDirectory:
        """当前组合根里的认人目录。"""
        port = composer.ports().get(OutboundDirectory)
        if port is None:
            raise GrantInvalid("people：对外渠道还没接，认不了人；先在「连接」里连上")
        return cast("OutboundDirectory", port)

    return get


def _effect_of(composer: Composer) -> Callable[[str], EffectClass | None]:
    """命令名 → 登记表里的效应（现取）；没登记为 None。"""

    def get(name: str) -> EffectClass | None:
        """查一条命令的效应。"""
        spec = composer.commands().get(name)
        return None if spec is None else spec.effect

    return get


def add_extension(composer: Composer, grants: Callable[[], GrantsApi]) -> None:
    """管家扩展 ``grants``：段生效才登记（管家扩展契约的 ``register`` 钩子也走这里）。"""
    if not composer.v2_active("grants"):
        return

    def directory() -> OutboundDirectory | None:
        """认人目录；对外渠道没接时为 None（扩展说清认不了人，不建卡）。"""
        return cast("OutboundDirectory | None", composer.ports().get(OutboundDirectory))

    composer.extend(StewardExtension, GrantsExtension(
        grants=grants, directory=directory, effect_of=_effect_of(composer),
        clock=clock_of(composer)))


def _compose_steward(composer: Composer, grants: Callable[[], GrantsApi]) -> None:
    """管家侧：扩展与定期到点的订阅。"""
    add_extension(composer, grants)
    runner = GrantScheduleRunner(
        grants=grants, commission=composer.require(CommissionApi).get,
        turns=composer.require(ScheduledTurns).get, notifier=composer.require(Notifier).get,
        issuer=composer.require(ScopeIssuer).get)
    composer.on_event("governance.GrantScheduleDue", runner, SCHEDULE_HANDLER)


def _limits(section: GrantsSection) -> GrantLimits:
    """配置段 → 领域上限。"""
    return GrantLimits(default_days=section.default_days, max_days=section.max_days,
                       expiry_notice_days=section.expiry_notice_days)


def compose(composer: Composer) -> None:
    """第 3 波 N2 的组合模块；段关着、或授权端口被覆盖时什么都不登记。"""
    if not composer.v2_active("grants"):
        return
    taken = composer.ports()
    if GrantsApi in taken or GrantLookup in taken:
        logger.info("GrantsApi / GrantLookup 已被覆盖交出，grants 段不另登记")
        return
    limits = _limits(cast("GrantsSection", composer.v2_section("grants")))
    storage = composer.require(Storage).get
    profiles = composer.require(OwnerProfiles).get
    scheduler = composer.require(Scheduler).get
    now = clock_of(composer)
    service = build_service(
        storage=storage, agenda=composer.require(AgendaApi).get,
        memory=composer.require(MemoryApi).get, profiles=profiles, scheduler=scheduler,
        catalog=_catalog(composer), clock=now, limits=limits,
        allow_peer=composer.v3_active())
    composer.provide(GrantsApi, service)
    composer.provide(GrantLookup, service)
    commands = GrantCommands(service=lambda: service, directory=_directory(composer),
                             undo=composer.require(UndoRegistry).get, clock=now)
    for spec in command_specs(commands):
        composer.register_command(spec)
    for query in query_specs(lambda: service):
        composer.register_query(query)
    handler = GrantTimerHandler(
        storage=storage, issuer=composer.require(ScopeIssuer).get,
        timers=GrantTimers(scheduler, limits), notifier=composer.require(Notifier).get,
        profiles=profiles, clock=now)
    composer.on_event("workflow.TimerFired", handler, HANDLER)
    _compose_steward(composer, lambda: service)
