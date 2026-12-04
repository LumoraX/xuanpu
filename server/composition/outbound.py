"""组合模块 ``outbound``：第 3 波 N1（对外发送与邀请）；段关着时什么都不登记。

段开关是 ``v2.outbound.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。
开着时：登记八条命令、三条查询与闸门事件的订阅（``outbound.decisions``），交出 ``OutboundApi``。

交出对外目录 ``LedgerOutboundDirectory``（``OutboundDirectory``；之前的模块已交出——测试的假实现——
就不再交）。它要的端口：

- ``ChannelSenders``（连接侧的守卫发送器，由 ``connections`` 在对外段开着时交出）：取用时才看组合根；
  收尾时没人交出就记一条 WARNING，发送一律按「渠道没连」失败（不假装发了）；
- ``SourceDirectory``（认人读通讯录、主日历）、``MemoryApi``（认人读记忆）：``require``。

另一个端口取用时才看组合根：

- ``OutwardNameSource``（主人的对外名义）：由管家侧交出；收尾时还没有就记一条 WARNING 并交出
  ``ProductDefaultOutwardName``——产品目标写明的默认名义。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.memory.api import MemoryApi
from server.contexts.outbound import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
from server.contexts.outbound.api import OutboundApi
from server.contexts.outbound.application.decisions import EVENTS, HANDLER_NAME, DraftDecisions
from server.contexts.outbound.application.ports import (
    ChannelSenders,
    OutboundPorts,
    OutwardNameSource,
    ProductDefaultOutwardName,
)
from server.contexts.outbound.application.views import OutboundReader
from server.contexts.outbound.forms import command_specs, query_specs
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v2_outbound import OutboundSection

logger = logging.getLogger(__name__)


def _settle_ports(composer: Composer) -> None:
    """收尾时下定论：连接侧发送器没接上就说一声；对外名义没人交出就说一声并交出产品默认。"""
    if isinstance(composer.ports().get(OutboundDirectory), LedgerOutboundDirectory) \
            and not composer.provided(ChannelSenders):
        logger.warning("对外段开着但没有 ChannelSenders 实现：发送一律按渠道没连失败")
    if not composer.provided(OutwardNameSource):
        logger.warning("对外段开着但管家侧没交出 OutwardNameSource：署名按产品默认的对外名义")
        composer.provide(OutwardNameSource, ProductDefaultOutwardName())


def _provide_directory(composer: Composer, settings: OutboundSection) -> None:
    """交出真目录（之前的模块已交出就不交）。"""
    if composer.provided(OutboundDirectory):
        return
    composer.provide(OutboundDirectory, LedgerOutboundDirectory(
        senders=lambda: cast("ChannelSenders | None", composer.ports().get(ChannelSenders)),
        sources=composer.require(SourceDirectory).get, memory=composer.require(MemoryApi).get,
        storage=composer.require(Storage).get, clock=clock_of(composer),
        cache_seconds=settings.resolve_cache_seconds))


def compose(composer: Composer) -> None:
    """第 3 波 N1 的组合模块；段关着时什么都不登记。"""
    if not composer.v2_active("outbound"):
        return
    settings = cast("OutboundSection", composer.v2_section("outbound"))
    _provide_directory(composer, settings)
    ports = OutboundPorts(
        storage=composer.require(Storage).get, gate=composer.require(Gate).get,
        undo=composer.require(UndoRegistry).get,
        directory=lambda: cast("OutboundDirectory | None",
                               composer.ports().get(OutboundDirectory)),
        outward=lambda: cast("OutwardNameSource", composer.port(OutwardNameSource)),
        profiles=composer.require(OwnerProfiles).get, issuer=composer.require(ScopeIssuer).get,
        clock=clock_of(composer), settings=settings)
    for spec in command_specs(ports):
        composer.register_command(spec)
    for query in query_specs(ports):
        composer.register_query(query)
    decisions = DraftDecisions(ports)
    for event in EVENTS:
        composer.on_event(event, decisions.handle, HANDLER_NAME)
    composer.provide(OutboundApi, OutboundReader(ports))
    composer.on_finish(_settle_ports)
