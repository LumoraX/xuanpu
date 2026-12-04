"""组合模块 ``silence``：第 3 波 N3（久不回时自己判断）。段关着时什么都不登记。

段开关是 ``v2.silence.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。生效时：

- 交出 ``SilencePlanner``（真闸门的 R12 经组合根现取它，判定时给 ``wait_until``）；
- 登记「等我」通知的措辞扩展 ``DecisionWording``（每件一条的通知由 W3-0 发，本线只给带期限的正文）；
- 登记两条命令、两条查询，与处理器 ``governance.silence``（建盯守、提醒、到点结算、回报）；
- 就绪时对账一次（补登定时、续上结算到一半的、补发没发的回报）；
- 管家侧：登记 ``SilenceExtension``（规划规则、在等的事进上下文、``silence_hold``）。

``SilencePlanner`` 已被 ``overrides`` 交出（测试与评测用 ``FakeSilence``）时整段不登记：覆盖的实现胜出。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from server.composition._clock import clock_of
from server.contexts.governance import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.governance.application.decision_notify import DecisionWording
from server.contexts.governance.silence.adapters.documents import settings_or_default
from server.contexts.governance.silence.application.deps import HANDLER, SilenceDeps
from server.contexts.governance.silence.application.planner import (
    SettingsSilencePlanner,
    limits_of,
)
from server.contexts.governance.silence.application.settings import SilenceCommands
from server.contexts.governance.silence.application.watcher import SUBSCRIBED, SilenceWatcher
from server.contexts.governance.silence.application.wording import SilenceWording
from server.contexts.outbound import events as _outbound_events  # noqa: F401 —— 登记改稿事件
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.silence.extension import SilenceExtension
from server.kernel.commands import CommandBus
from server.kernel.gate.ports import Gate, SilencePlanner, UndoRegistry
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.composition import Composer
    from server.contexts.governance.silence.domain.settings import SilenceSettings
    from server.kernel.config_sections.v2_silence import SilenceSection
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)


def _settings_reader(storage: Callable[[], Storage],
                     default_hours: int) -> Callable[[Scope], Any]:
    """主人设置的读法（没改过用配置的缺省时长）。"""

    async def read(scope: Scope) -> SilenceSettings:
        """读一份设置。"""
        return await settings_or_default(storage().documents, scope, default_hours)

    return read


def add_extension(composer: Composer) -> None:
    """管家扩展 ``silence``：段生效才登记（管家扩展契约的 ``register`` 钩子也走这里）。"""
    if not composer.v2_active("silence"):
        return

    async def query(scope: Scope, name: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        """经命令总线查本线的查询。"""
        bus = cast("CommandBus", composer.port(CommandBus))
        return cast("Mapping[str, Any]", await bus.query(scope, name, params))

    composer.extend(StewardExtension, SilenceExtension(
        query=query, profiles=composer.require(OwnerProfiles).get, clock=clock_of(composer)))


def compose(composer: Composer) -> None:
    """第 3 波 N3 的组合模块；段关着、或规划端口被覆盖时什么都不登记。"""
    if not composer.v2_active("silence"):
        return
    if SilencePlanner in composer.ports():
        logger.info("SilencePlanner 已被覆盖交出，silence 段不另登记")
        return
    section = cast("SilenceSection", composer.v2_section("silence"))
    storage = composer.require(Storage).get
    notifier = composer.require(Notifier).get
    profiles = composer.require(OwnerProfiles).get
    now = clock_of(composer)
    limits = limits_of(section)
    settings = _settings_reader(storage, section.default_hours)
    composer.provide(SilencePlanner, SettingsSilencePlanner(
        settings=settings, notifier=notifier, profiles=profiles, limits=limits))
    composer.extend(DecisionWording, SilenceWording(settings=settings, profiles=profiles,
                                                    clock=now))
    deps = SilenceDeps(storage=storage, gate=composer.require(Gate).get, notifier=notifier,
                       profiles=profiles, scheduler=composer.require(Scheduler).get,
                       issuer=composer.require(ScopeIssuer).get, settings=settings,
                       limits=limits, clock=now)
    commands = SilenceCommands(deps, undo=composer.require(UndoRegistry).get,
                               default_hours=section.default_hours)
    for spec in commands.command_specs():
        composer.register_command(spec)
    for query in commands.query_specs():
        composer.register_query(query)
    watcher = SilenceWatcher(deps)
    for event in SUBSCRIBED:
        composer.on_event(event, watcher, HANDLER)
    composer.on_ready(lambda c: watcher.reconcile_all())
    add_extension(composer)
