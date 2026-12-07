"""组合模块 ``gate``：闸门与撤回（L6）：判定、等我定、留痕、撤回。

接上真闸门 ``GovernedGate``、撤回登记处 ``GovernedUndo``、治理入口 ``GovernanceService``；登记
治理的两条命令与三条查询；``memory.AssertionForgotten`` 留痕、每日清理的事件处理器与就绪回调。
不交出 ``CommandBus``：组合根收尾时用这里交出的 ``Gate`` 造总线，撤回登记处到那时才取总线。

第二版开着时（W3-0 契约稿第 3.3、4.3 节）：真闸门用第二版表与组合根的盖戳钥匙（与总线同一把），
授权、久不回两段开着时注入它们的端口；交出暂存 ``DeferredStore``，登记门后执行的六个绑定与重启恢复。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Literal, cast

from server.composition._clock import clock_of
from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.api import GovernanceApi
from server.contexts.governance.application.decision_notify import (
    HANDLER_NAME,
    DecisionNotices,
    DecisionWording,
)
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.application.governance_service import GovernanceService
from server.contexts.governance.application.handlers import ForgottenTrail, Sweeper
from server.contexts.governance.application.undo_service import GovernedUndo
from server.contexts.governance.forms import command_specs, query_specs
from server.kernel.commands import CommandBus
from server.kernel.commands_deferred import DeferredRunner, DeferredStore, DocumentDeferredStore
from server.kernel.events.registry import UnknownEventType, registered
from server.kernel.gate.ports import Gate, GrantLookup, SilencePlanner, UndoRegistry
from server.kernel.models.ports import UsageBudget
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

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


def _compose_decision_notices(composer: Composer) -> None:
    """第二版：每个 ``DecisionRequested`` 发一条「等我」通知（契约稿第 3.3 节末；开工前评审 R5）。

    措辞扩展处理时现取（N3 在自己的组合模块里 ``extend``，与模块先后无关）；第二版关着不登记。
    """
    notices = DecisionNotices(
        storage=composer.require(Storage).get, notifier=composer.require(Notifier).get,
        profiles=composer.require(OwnerProfiles).get,
        wordings=lambda: composer.extensions(DecisionWording),
        issuer=composer.require(ScopeIssuer).get)
    composer.on_event("governance.DecisionRequested", notices.on_requested, HANDLER_NAME)


RUN_EVENTS = ("governance.DecisionMade", "governance.SilenceSettled")
"""执行分支订阅的事件（只办 ``approved``、``act=true``）。"""

VOID_EVENTS = ("governance.DecisionMade", "governance.SilenceSettled",
               "governance.DecisionWithdrawn")
"""作废分支订阅的事件（只办 ``rejected``、``act=false``、收回）。"""


def _optional_port[T](composer: Composer, port_type: type[T], *, segment: str,
                      rule: str) -> Callable[[], T | None] | None:
    """第二版某一段的端口的延迟取法：段关着交回 ``None``（规则永远不命中）。

    段开着时交回一个判定时才看组合根的取法；收尾时若没人交出这个端口（那条线还没合入）记一条
    WARNING——这时判定照常走，对应的规则不命中，只会多停在门前（R12），不是放宽。
    """
    if not composer.v2_active(segment):
        return None

    def warn_if_absent(c: Composer) -> None:
        """收尾时下定论：没人交出就说一声。"""
        if not c.provided(port_type):
            logger.warning("%s 段开着但没有 %s 实现，%s 不会命中", segment, port_type.__name__,
                           rule)

    composer.on_finish(warn_if_absent)

    def get() -> T | None:
        """当前组合根里的实现；没有交回 None。"""
        return cast("T | None", composer.ports().get(port_type))

    return get


def _make_gate(composer: Composer, now: Callable[[], datetime]) -> GovernedGate:
    """真闸门：第三版开着时用第三版表并注入资料，仅第二版开着时用第二版表，关着时用第一版表。"""
    storage = composer.require(Storage).get
    budget = composer.require(UsageBudget).get
    if not composer.v2_active():
        return GovernedGate(storage=storage, budget=budget, clock=now)
    grants = _optional_port(composer, GrantLookup, segment="grants", rule="R11")
    silence = _optional_port(composer, SilencePlanner, segment="silence",
                             rule="久不回的 wait_until")
    table: Literal["v2", "v3"] = "v3" if composer.v3_active() else "v2"
    profiles = composer.require(OwnerProfiles).get if table == "v3" else None
    return GovernedGate(storage=storage, budget=budget, clock=now, grants=grants,
                        silence=silence, table=table, seal_key=composer.seal_key(),
                        profiles=profiles)


def _compose_deferred(composer: Composer, now: Callable[[], datetime]) -> None:
    """第二版的门后执行：交出暂存，登记执行、作废、清孤儿三个处理器与重启恢复。"""
    storage = composer.require(Storage).get
    store = DocumentDeferredStore(storage, clock=now)
    composer.provide(DeferredStore, store)
    runner = DeferredRunner(
        store=store, bus=lambda: cast("CommandBus", composer.port(CommandBus)),
        gate=composer.require(Gate).get, storage=storage,
        issuer=composer.require(ScopeIssuer).get, scheduler=composer.require(Scheduler).get,
        clock=now)
    for event in RUN_EVENTS:
        composer.on_event(event, runner.run_branch, "commands.deferred_run")
    for event in VOID_EVENTS:
        composer.on_event(event, runner.void_branch, "commands.deferred_void")
    composer.on_event("workflow.TimerFired", runner.on_timer, "commands.deferred_sweep")
    composer.on_ready(lambda c: runner.recover_all())


def compose(composer: Composer) -> None:
    """把治理接进组合根。"""
    section = cast("GateSection", composer.config_section("gate"))
    storage = composer.require(Storage).get
    issuer = composer.require(ScopeIssuer).get
    scheduler = composer.require(Scheduler).get
    profiles = composer.require(OwnerProfiles).get
    now = clock_of(composer)
    gate = _make_gate(composer, now)
    undo = GovernedUndo(storage=storage, bus=lambda: cast("CommandBus", composer.port(CommandBus)),
                        clock=now, timeout_seconds=section.undo_timeout_seconds)
    gov = GovernanceService(storage=storage, undo=undo)
    composer.provide(Gate, gate)
    composer.provide(UndoRegistry, undo)
    composer.provide(GovernanceApi, gov)
    for spec in command_specs(gate=lambda: gate, undo=lambda: undo):
        composer.register_command(spec)
    for query in query_specs(gov=lambda: gov, undo=lambda: undo, v2=composer.v2_active()):
        composer.register_query(query)
    if composer.v2_active():
        _compose_decision_notices(composer)
        _compose_deferred(composer, now)
    sweeper = Sweeper(storage=storage, issuer=issuer, scheduler=scheduler, profiles=profiles,
                      clock=now, hour=section.sweep_hour)
    if _forgotten_event_known():
        composer.on_event(FORGOTTEN_EVENT, ForgottenTrail(storage=storage, issuer=issuer),
                          "governance.forgotten")
    composer.on_event("workflow.TimerFired", sweeper.on_timer, "governance.sweep")
    composer.on_event("governance.GateDecided", sweeper.on_decided, "governance.sweep_plan")
    composer.on_event("governance.UndoRegistered", sweeper.on_decided,
                      "governance.sweep_plan_undo")
    composer.on_ready(lambda c: sweeper.ensure_all())
    composer.migration_set("governance")
