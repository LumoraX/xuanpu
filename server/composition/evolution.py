"""组合模块 ``evolution``：第 4 波 E1（进化流水线与 L0 裁判）的真实现组合。

段开关是 ``v3.evolution.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
段关着、或 ``EvolutionApi`` 已被 ``overrides`` 交出时什么都不登记。生效时：

- 交出 ``EvolutionApi`` 真实现 ``EvolutionService``（按 ``Scope`` 隔离，使用 ``evolution.*`` 五集合）；
- 登记四条只许主人/组织管理员执行的命令（``evolution.approve_proposal``、``reject_proposal``、
  ``rollback_capability``、``share_conversation``）与三条查询（``evolution.proposals``、
  ``releases``、``shared_trajectories``）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.evolution import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.evolution.api import EvolutionApi
from server.contexts.evolution.v3.application.service import EvolutionService
from server.contexts.evolution.v3.forms import command_specs, query_specs
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.api import ConversationApi
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.plugins.ports import OwnerPluginHost, SandboxTestRunner
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v3_evolution import EvolutionSection

logger = logging.getLogger(__name__)


def compose(composer: Composer) -> None:
    """第 4 波 E1 的组合模块；段关着或端口被覆盖时什么都不登记。"""
    if not composer.v3_active("evolution"):
        return
    if EvolutionApi in composer.ports():
        logger.info("EvolutionApi 已被覆盖交出，evolution 段不另登记")
        return

    section = cast("EvolutionSection", composer.v3_section("evolution"))
    service = EvolutionService(
        storage=composer.require(Storage).get,
        plugin_host=composer.require(OwnerPluginHost).get,
        sandbox_runner=composer.require(SandboxTestRunner).get,
        memory=composer.require(MemoryApi).get,
        profiles=composer.require(OwnerProfiles).get,
        conversation=composer.require(ConversationApi).get,
        clock=clock_of(composer),
        section=section,
    )
    composer.provide(EvolutionApi, service)
    for spec in command_specs(lambda: service):
        composer.register_command(spec)
    for query in query_specs(lambda: service):
        composer.register_query(query)
