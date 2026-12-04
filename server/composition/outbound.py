"""组合模块 ``outbound``：第 3 波 N1（对外发送与邀请）；段关着时什么都不登记。

段开关是 ``v2.outbound.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。
开着时：登记八条命令、三条查询与闸门事件的订阅（``outbound.decisions``），交出 ``OutboundApi``；
收到的邀请（``application/invitations.py``）：``outbound.InvitationSeen`` → 按授权回复
（``outbound.invitations``）、``workflow.TimerFired`` → 定时读主日历（``outbound.invitation_scan``）、
授权确认或延期 → 补排定时（``outbound.invitation_scan_plan``），就绪时给有授权的主人补排；
看邀请列表的查询先按 5 分钟刷新读一次。长期授权 ``GrantsApi`` 取用时才看组合根，收尾时没人交出
就记 WARNING（不定时、不派）。

交出对外目录 ``LedgerOutboundDirectory``（``OutboundDirectory``；之前的模块已交出——测试的假实现——
就不再交）。它要的端口：

- ``ChannelSenders``（连接侧的守卫发送器，由 ``connections`` 在对外段开着时交出）：取用时才看组合根；
  收尾时没人交出就记一条 WARNING，发送一律按「渠道没连」失败（不假装发了）；
- ``SourceDirectory``（认人读通讯录、主日历）、``MemoryApi``（认人读记忆）：``require``。

管家侧（``steward/outbound/``）：

- 交出 ``OutwardNameSource`` 的真实现 ``StewardOutwardName``（读管家档案的 ``outward_mode``；之前的
  模块已交出——测试的假实现——就不再交）；
- 登记管家扩展 ``OutboundExtension``（``composer.extend(StewardExtension, …)``）：两个规划工具
  ``outbound_send``、``outbound_reply_invite``。段关着时都不做，管家工具里就没有 ``outbound_*``。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.governance.api import GrantsApi
from server.contexts.memory.api import MemoryApi
from server.contexts.outbound import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
from server.contexts.outbound.api import OutboundApi
from server.contexts.outbound.application.decisions import EVENTS, HANDLER_NAME, DraftDecisions
from server.contexts.outbound.application.invitations import (
    GRANT_EVENTS,
    PLAN_HANDLER,
    SEEN_HANDLER,
    TIMER_HANDLER,
    InvitationAutoReply,
    InvitationScanner,
    InvitationTimer,
)
from server.contexts.outbound.application.ports import (
    ChannelSenders,
    OrganizerLookup,
    OutboundPorts,
    OutwardNameSource,
)
from server.contexts.outbound.application.views import OutboundReader
from server.contexts.outbound.forms import command_specs, query_specs
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.application.soul_service import SoulService
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.outbound.extension import OutboundExtension
from server.contexts.steward.outbound.outward_name import StewardOutwardName
from server.kernel.commands import CommandBus
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v2_outbound import OutboundSection

logger = logging.getLogger(__name__)


def _settle_ports(composer: Composer) -> None:
    """收尾时下定论：连接侧发送器没接上就说一声。"""
    if isinstance(composer.ports().get(OutboundDirectory), LedgerOutboundDirectory) \
            and not composer.provided(ChannelSenders):
        logger.warning("对外段开着但没有 ChannelSenders 实现：发送一律按渠道没连失败")


def _compose_steward_side(composer: Composer, settings: OutboundSection,
                          api: OutboundApi) -> None:
    """管家侧：交出对外名义的真实现、登记管家扩展（N1 稿第 5.4、5.8 节）。"""
    if not composer.provided(OutwardNameSource):
        now = clock_of(composer)
        souls = SoulService(StewardDocuments(composer.require(Storage).get, clock=now),
                            clock=now)
        composer.provide(OutwardNameSource, StewardOutwardName(souls))
    composer.extend(StewardExtension, OutboundExtension(
        api=lambda: api,
        directory=lambda: cast("OutboundDirectory | None",
                               composer.ports().get(OutboundDirectory)),
        profiles=composer.require(OwnerProfiles).get, preview_chars=settings.preview_chars))


def _provide_directory(composer: Composer, settings: OutboundSection) -> None:
    """交出真目录（之前的模块已交出就不交）。"""
    if composer.provided(OutboundDirectory):
        return
    composer.provide(OutboundDirectory, LedgerOutboundDirectory(
        senders=lambda: cast("ChannelSenders | None", composer.ports().get(ChannelSenders)),
        sources=composer.require(SourceDirectory).get, memory=composer.require(MemoryApi).get,
        storage=composer.require(Storage).get, clock=clock_of(composer),
        cache_seconds=settings.resolve_cache_seconds))


def _lookup(composer: Composer) -> OrganizerLookup | None:
    """认组织者的目录：只有真目录会按地址认人；别的（测试的假目录）交回 ``None``。"""
    directory = composer.ports().get(OutboundDirectory)
    return directory if isinstance(directory, LedgerOutboundDirectory) else None


def _grants(composer: Composer) -> GrantsApi | None:
    """长期授权（N2）；没交出交回 ``None``：不定时读、不按授权派回邀请。"""
    return cast("GrantsApi | None", composer.ports().get(GrantsApi))


def _warn_without_grants(composer: Composer) -> None:
    """收尾时下定论：长期授权没人交出就说一声。"""
    if not composer.provided(GrantsApi):
        logger.warning("对外段开着但没有 GrantsApi 实现：不定时读邀请，也不按授权回邀请")


def _compose_invitations(composer: Composer, ports: OutboundPorts) -> InvitationScanner:
    """收到的邀请：扫描器、``InvitationSeen`` 的按授权回复、定时与它的补排（N1 稿第 5.5 节）。"""
    scanner = InvitationScanner(ports, sources=composer.require(SourceDirectory).get,
                                lookup=lambda: _lookup(composer))
    auto = InvitationAutoReply(ports, grants=lambda: _grants(composer),
                               bus=lambda: cast("CommandBus", composer.port(CommandBus)))
    storage = composer.require(Storage).get
    timer = InvitationTimer(ports, scanner, grants=lambda: _grants(composer),
                            scheduler=composer.require(Scheduler).get,
                            owners=lambda: storage().owners())
    composer.on_event("outbound.InvitationSeen", auto.handle, SEEN_HANDLER)
    composer.on_event("workflow.TimerFired", timer.on_timer, TIMER_HANDLER)
    for event in GRANT_EVENTS:
        composer.on_event(event, timer.on_grant, PLAN_HANDLER)
    composer.on_ready(lambda c: timer.ensure_all())
    composer.on_finish(_warn_without_grants)
    return scanner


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
    scanner = _compose_invitations(composer, ports)
    for query in query_specs(ports, refresh=scanner.refresh_if_stale):
        composer.register_query(query)
    decisions = DraftDecisions(ports)
    for event in EVENTS:
        composer.on_event(event, decisions.handle, HANDLER_NAME)
    api = OutboundReader(ports)
    composer.provide(OutboundApi, api)
    _compose_steward_side(composer, settings, api)
    composer.on_finish(_settle_ports)
