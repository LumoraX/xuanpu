"""组合模块 ``gate``：闸门与撤回（L6）：判定、等我定、留痕、撤回。

接上真闸门 ``GovernedGate``、撤回登记处 ``GovernedUndo``、治理入口 ``GovernanceService``；登记
治理的两条命令与三条查询；``memory.AssertionForgotten`` 留痕、每日清理的事件处理器与就绪回调。
不交出 ``CommandBus``：组合根收尾时用这里交出的 ``Gate`` 造总线，撤回登记处到那时才取总线。
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.api import GovernanceApi
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.application.governance_service import GovernanceService
from server.contexts.governance.application.handlers import ForgottenTrail, Sweeper
from server.contexts.governance.application.undo_service import GovernedUndo
from server.contexts.governance.forms import command_specs, query_specs
from server.kernel.commands import CommandBus
from server.kernel.events.registry import UnknownEventType, registered
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.models.ports import UsageBudget
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.gate import GateSection


logger = logging.getLogger(__name__)

FORGOTTEN_EVENT = "memory.AssertionForgotten"


def _forgotten_event_known() -> bool:
    """记忆线的「忘掉了」事件类型登记了没有。

    这个事件归记忆线（L7）定义；它并进来之前没有任何「忘掉」会发生，也就没有痕迹要留，所以
    先不订阅，并明说跳过了——不是悄悄吞掉。
    """
    try:
        registered(FORGOTTEN_EVENT)
    except UnknownEventType:
        logger.warning("记忆线的 %s 事件还没登记，跳过「忘掉了」留痕的订阅", FORGOTTEN_EVENT)
        return False
    return True


def _now() -> datetime:
    """带时区的当前时间。"""
    return datetime.now(UTC)


def compose(composer: Composer) -> None:
    """把治理接进组合根。"""
    section = cast("GateSection", composer.config_section("gate"))
    storage = composer.require(Storage).get
    issuer = composer.require(ScopeIssuer).get
    scheduler = composer.require(Scheduler).get
    profiles = composer.require(OwnerProfiles).get
    gate = GovernedGate(storage=storage, budget=composer.require(UsageBudget).get, clock=_now)
    undo = GovernedUndo(storage=storage, bus=lambda: cast("CommandBus", composer.port(CommandBus)),
                        clock=_now, timeout_seconds=section.undo_timeout_seconds)
    gov = GovernanceService(storage=storage, undo=undo)
    composer.provide(Gate, gate)
    composer.provide(UndoRegistry, undo)
    composer.provide(GovernanceApi, gov)
    for spec in command_specs(gate=lambda: gate, undo=lambda: undo):
        composer.register_command(spec)
    for query in query_specs(gov=lambda: gov, undo=lambda: undo):
        composer.register_query(query)
    sweeper = Sweeper(storage=storage, issuer=issuer, scheduler=scheduler, profiles=profiles,
                      clock=_now, hour=section.sweep_hour)
    if _forgotten_event_known():
        composer.on_event(FORGOTTEN_EVENT, ForgottenTrail(storage=storage, issuer=issuer),
                          "governance.forgotten")
    composer.on_event("workflow.TimerFired", sweeper.on_timer, "governance.sweep")
    composer.on_event("governance.GateDecided", sweeper.on_decided, "governance.sweep_plan")
    composer.on_event("governance.UndoRegistered", sweeper.on_decided,
                      "governance.sweep_plan_undo")
    composer.on_ready(lambda c: sweeper.ensure_all())
    composer.migration_set("governance")
