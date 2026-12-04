"""组合模块 ``outbound``：第 3 波 N1（对外发送与邀请）；段关着时什么都不登记。

段开关是 ``v2.outbound.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。
开着时：登记八条命令、三条查询与闸门事件的订阅（``outbound.decisions``），交出 ``OutboundApi``。

两个端口取用时才看组合根：

- ``OutboundDirectory``（对外目录）：真实现 ``LedgerOutboundDirectory`` 由 Task 5 在本模块交出；
  收尾时还没有就记一条 WARNING，发送一律按「渠道没连」失败（不假装发了）；
- ``OutwardNameSource``（主人的对外名义）：由管家侧交出；收尾时还没有就记一条 WARNING 并交出
  ``ProductDefaultOutwardName``——产品目标写明的默认名义。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.outbound import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.outbound.api import OutboundApi
from server.contexts.outbound.application.decisions import EVENTS, HANDLER_NAME, DraftDecisions
from server.contexts.outbound.application.ports import (
    OutboundPorts,
    OutwardNameSource,
    ProductDefaultOutwardName,
)
from server.contexts.outbound.application.views import OutboundReader
from server.contexts.outbound.forms import command_specs, query_specs
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v2_outbound import OutboundSection

logger = logging.getLogger(__name__)


def _settle_ports(composer: Composer) -> None:
    """收尾时下定论：对外目录没接上就说一声；对外名义没人交出就说一声并交出产品默认。"""
    if not composer.provided(OutboundDirectory):
        logger.warning("对外段开着但没有 OutboundDirectory 实现：发送一律按渠道没连失败")
    if not composer.provided(OutwardNameSource):
        logger.warning("对外段开着但管家侧没交出 OutwardNameSource：署名按产品默认的对外名义")
        composer.provide(OutwardNameSource, ProductDefaultOutwardName())


def compose(composer: Composer) -> None:
    """第 3 波 N1 的组合模块；段关着时什么都不登记。"""
    if not composer.v2_active("outbound"):
        return
    settings = cast("OutboundSection", composer.v2_section("outbound"))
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
