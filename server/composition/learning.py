"""组合模块 ``learning``：第 4 波 E2（越用越懂与自己长本事）。段关着时什么都不登记。

段开关是 ``v3.learning.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
生效时接上：
- ``LearningStewardExtension(name="learning")``（经 ``composer.extend(StewardExtension, ...)`` 接入）；
- 领域命令 ``learning.forget_correction`` / ``learning.restore_correction`` 与查询 ``learning.insights``；
- 不含内容的本机匿名计数事件监听（``CounterListener``）；
- 重复委托模式检测与 90 天拒绝静默（``SkillProposer``）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.agenda.api import AgendaApi
from server.contexts.evolution.api import EvolutionApi
from server.contexts.governance.api import GovernanceApi
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.learning import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.steward.learning.adapters.documents import LearningDocuments
from server.contexts.steward.learning.application.correction import CorrectionOrchestrator
from server.contexts.steward.learning.application.counter_listener import (
    HANDLER_NAME as COUNTER_HANDLER,
)
from server.contexts.steward.learning.application.counter_listener import CounterListener
from server.contexts.steward.learning.application.extension import LearningStewardExtension
from server.contexts.steward.learning.application.proposer import (
    COMMISSION_HANDLER_NAME,
    REJECT_HANDLER_NAME,
    SkillProposer,
)
from server.contexts.steward.learning.forms import LearningHandlers, command_specs, query_specs
from server.kernel.events.registry import UnknownEventType, registered
from server.kernel.gate.ports import UndoRegistry
from server.kernel.models.ports import UsageBudget
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.composition import Composer
    from server.kernel.config_sections.v3_learning import LearningSection
    from server.kernel.events.envelope import EventEnvelope

logger = logging.getLogger(__name__)


def _subscribe(
    composer: Composer,
    event_name: str,
    handler: Callable[[EventEnvelope], Awaitable[None]],
    name: str,
) -> None:
    """订阅一种事件；若该事件类型尚未登记则记 WARNING 跳过。"""
    try:
        registered(event_name)
    except UnknownEventType:
        logger.warning("事件 %s 尚未登记，处理器 %s 先跳过订阅", event_name, name)
        return
    composer.on_event(event_name, handler, name)


def add_extension(
    composer: Composer,
    *,
    docs: LearningDocuments,
    agenda: Callable[[], AgendaApi],
    memory: Callable[[], MemoryApi],
    governance: Callable[[], GovernanceApi],
) -> None:
    """登记管家扩展 ``learning``（段生效才登记，供组合模块与契约测试共用）。"""
    if not composer.v3_active("learning"):
        return
    orchestrator = CorrectionOrchestrator(
        docs,
        agenda=agenda,
        memory=memory,
        governance=governance,
        clock=clock_of(composer),
    )
    composer.extend(
        StewardExtension,
        LearningStewardExtension(orchestrator=orchestrator, memory=memory),
    )


def compose(composer: Composer) -> None:
    """第 4 波 E2 的组合模块；段关着时什么都不登记。"""
    if not composer.v3_active("learning"):
        return

    section = cast("LearningSection", composer.v3_section("learning"))
    storage = composer.require(Storage).get
    now = clock_of(composer)
    docs = LearningDocuments(storage)
    steward_docs = StewardDocuments(storage, clock=now)
    memory = composer.require(MemoryApi).get
    agenda = composer.require(AgendaApi).get
    governance = composer.require(GovernanceApi).get
    issuer = composer.require(ScopeIssuer).get

    add_extension(composer, docs=docs, agenda=agenda, memory=memory, governance=governance)

    handlers = LearningHandlers(
        docs, memory=memory, undo=composer.require(UndoRegistry).get,
    )
    for spec in command_specs(handlers):
        composer.register_command(spec)
    for query in query_specs(handlers):
        composer.register_query(query)

    counters = CounterListener(docs, issuer=issuer, clock=now)
    _subscribe(composer, "steward.CorrectionLearned", counters.on_correction_learned, COUNTER_HANDLER)
    _subscribe(composer, "governance.UndoPerformed", counters.on_undo_performed, COUNTER_HANDLER)
    _subscribe(composer, "steward.ConcernDismissed", counters.on_concern_dismissed, COUNTER_HANDLER)
    _subscribe(composer, "steward.PatternSpotted", counters.on_pattern_spotted, COUNTER_HANDLER)
    _subscribe(composer, "evolution.CapabilityApproved", counters.on_capability_approved, COUNTER_HANDLER)
    _subscribe(
        composer, "evolution.CapabilityRolledBack", counters.on_capability_rolled_back, COUNTER_HANDLER,
    )

    proposer = SkillProposer(
        docs,
        evolution=composer.require(EvolutionApi).get,
        budget=composer.require(UsageBudget).get,
        notifier=composer.require(Notifier).get,
        profiles=composer.require(OwnerProfiles).get,
        issuer=issuer,
        clock=now,
        section=section,
        steward_docs=lambda: steward_docs,
    )
    _subscribe(
        composer, "evolution.CapabilityRejected", proposer.on_capability_rejected, REJECT_HANDLER_NAME,
    )
    _subscribe(
        composer, "steward.CommissionClosed", proposer.on_commission_closed, COMMISSION_HANDLER_NAME,
    )


__all__ = ["add_extension", "compose"]
