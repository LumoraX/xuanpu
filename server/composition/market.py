"""组合模块 ``market``：第 4 波 M1（官方市场与插件签名）。段关着时什么都不登记。

段开关是 ``v3.market.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
生效时：
- 交出 ``MarketCatalogPort`` 真实现 ``MarketCatalogService``；
- 登记 ``market.install_official``、``market.install_external`` 两条领域命令（归「更多 · 连接」栏，
  ``effect=OWNER_DOMAIN``，``touches={"plugin"}``）以及 ``market.items``、``market.inspect`` 查询。

若 ``MarketCatalogPort`` 已被 ``overrides`` 提前交出（如测试替身），本模块不覆盖且不重复登记。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.notify.ports import Notifier
from server.kernel.plugins import events as _plugin_events  # noqa: F401 —— 导入即登记事件类型
from server.kernel.plugins.market_v3.commands import (
    MarketCommands,
    command_specs,
    query_specs,
)
from server.kernel.plugins.market_v3.service import MarketCatalogService
from server.kernel.plugins.ports import MarketCatalogPort, OwnerPluginHost
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v3_market import MarketSection

logger = logging.getLogger(__name__)


def compose(composer: Composer) -> None:
    """第 4 波 M1 的组合模块；段关着或端口被覆盖时什么都不登记。"""
    if not composer.v3_active("market"):
        return
    if MarketCatalogPort in composer.ports():
        logger.info("MarketCatalogPort 已被覆盖交出，market 段不另登记")
        return
    section = cast("MarketSection", composer.v3_section("market"))
    storage = composer.require(Storage).get
    host = composer.require(OwnerPluginHost).get
    gate = composer.require(Gate).get
    undo = composer.require(UndoRegistry).get
    notifier = composer.require(Notifier).get
    now = clock_of(composer)
    service = MarketCatalogService(
        section,
        storage=storage,
        clock=now,
        host=host,
        gate=gate,
        notifier=notifier,
    )
    composer.provide(MarketCatalogPort, service)
    commands = MarketCommands(service=lambda: service, storage=storage, undo=undo)
    for spec in command_specs(commands):
        composer.register_command(spec)
    for query in query_specs(commands):
        composer.register_query(query)
