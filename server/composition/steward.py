"""组合模块 ``steward``：管家（L8）：对话、魂、委托与晨报。

接上对话服务 ``ConversationService``（交出 ``ConversationApi``，进程内与 ``/v2/conversation`` 共用）、
一轮管家 ``TurnRunner``、跟进 ``FollowUps``、注意力预算 ``StoredAttentionBudget``、匠人回报
``CommissionReports``、晨报 ``BriefService`` 与魂 ``SoulService``；登记本线的命令与查询、
``StewardExportable``、工作者 ``steward.turns``、就绪回调（补办没办完的对话、给每位主人排晨报）与
事件处理器。配置取 ``composer.config_section("steward")``。

- ``SourceDirectory``（L5）是必需端口：一轮管家经它读主人的邮箱（``read_mail``，第 2 波 I1）。
- ``WebSearch`` 不 ``require``：用到时才看组合根里有没有，没有就是「到外面不可用」（契约变更请求 3）。
- 资料库（``VaultApi``）与工坊（``WorkshopApi``，L9）是必需端口（``require``，第 2 波 I1 起）：
  L9 已并进主干，组合根里没有它们就在 ``compose_all`` 收尾时报缺，不再等用到时才发现。
- 第二版开着时（W3-0 契约稿第 6、12.2 节）：管家的允许清单并上 ``v2.butler_commands()``、派命令走
  第二版的来源；交出 ``OwnerWords``（``StewardOwnerWords``）与 ``ScheduledTurns``；扩展登记表
  ``StewardExtensions`` 在收尾时按 ``composer.extensions(StewardExtension)`` 造一次、各轮共用，
  规划规则接上 ``planner_rules_v2`` 与各扩展的 ``rules()``。关着时一样都不做。
- 别线的事件类型（如工坊 L9 的 ``workshop.JobAccepted``）还没登记时不订阅，记一条 WARNING——
  那条线没并进来就不会有这种事件；登记了就照常订阅。组合因此不会因别线未到而失败。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from server.composition._clock import clock_of
from server.contexts.agenda.api import AgendaApi
from server.contexts.governance.api import GovernanceApi
from server.contexts.memory.api import MemoryApi
from server.contexts.steward import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.adapters.exportable import StewardExportable
from server.contexts.steward.api import ConversationApi, ReorganizeApi
from server.contexts.steward.application.acting import (
    ButlerActions,
    StewardOwnerWords,
    ToolCatalog,
)
from server.contexts.steward.application.attention import StoredAttentionBudget
from server.contexts.steward.application.brief import BriefService
from server.contexts.steward.application.commissions import CommissionReports
from server.contexts.steward.application.conversation import ConversationService
from server.contexts.steward.application.filing import Filing
from server.contexts.steward.application.followups import FollowUps
from server.contexts.steward.application.heartbeat import HeartbeatService
from server.contexts.steward.application.planner import planner_rules_v2
from server.contexts.steward.application.reorganize import ReorganizeService
from server.contexts.steward.application.soul_service import SoulService
from server.contexts.steward.application.turn import TurnRunner
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.steward.extensions import ScheduledTurns, StewardExtension, StewardExtensions
from server.contexts.steward.forms import command_specs, query_specs
from server.contexts.steward.inquiry.application.search import PolicySource
from server.contexts.vault.api import VaultApi
from server.contexts.workshop.api import WorkshopApi
from server.kernel.commands import CommandBus
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.connectors.sources import SourceDirectory, WebSearch
from server.kernel.events.ports import PresenceTracker
from server.kernel.events.registry import UnknownEventType, registered
from server.kernel.gate.ports import OwnerWords, UndoRegistry
from server.kernel.models.ports import ModelGateway, UsageBudget
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import OwnerInventory, Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from server.composition import Composer
    from server.kernel.config_sections.steward import StewardSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Label, Scope

logger = logging.getLogger(__name__)

WORKER = "steward.turns"


def _optional_web_search(composer: Composer) -> Callable[[], WebSearch | None]:
    """搜索的延迟取法：用到时才看组合根里有没有；没有交回 None（一轮管家据此说「到外面不可用」）。"""

    def get() -> WebSearch | None:
        """当前组合根里的搜索；没有交回 None。"""
        port = composer.ports().get(WebSearch)
        if port is None:
            logger.info("组合根里没有 WebSearch，这一轮到外面不可用")
            return None
        return cast("WebSearch", port)

    return get


def _optional_presence(composer: Composer) -> Callable[[], PresenceTracker | None]:
    """在线状态的延迟取法：组合根里有就用，没有返回 None。"""

    def get() -> PresenceTracker | None:
        """当前组合根里的在线状态跟踪器；没有交回 None。"""
        port = composer.ports().get(PresenceTracker)
        return None if port is None else cast("PresenceTracker", port)

    return get


def _subscribe(composer: Composer, type_: str,
               handler: Callable[[EventEnvelope], Awaitable[None]], name: str) -> None:
    """订阅一种事件；类型还没登记（那条线没并进来）就不订阅，记 WARNING 说明跳过了。"""
    try:
        registered(type_)
    except UnknownEventType:
        logger.warning("事件 %s 还没登记（那条线还没并进来），处理器 %s 先不订阅它", type_, name)
        return
    composer.on_event(type_, handler, name)


def compose(composer: Composer) -> None:
    """把管家线接进组合根。"""
    section = cast("StewardSection", composer.config_section("steward"))
    storage = composer.require(Storage).get
    now = clock_of(composer)
    docs = StewardDocuments(storage, clock=now)
    souls = SoulService(docs, clock=now)
    attention = StoredAttentionBudget(docs, max_surfaced=section.max_surfaced,
                                      dedupe_hours=section.surface_dedupe_hours)
    issuer = composer.require(ScopeIssuer).get
    notifier = composer.require(Notifier).get
    profiles = composer.require(OwnerProfiles).get
    model = composer.require(ModelGateway).get
    commission = composer.require(CommissionApi).get
    agenda = composer.require(AgendaApi).get
    workshop = composer.require(WorkshopApi).get
    followups = FollowUps(docs, commission=commission, agenda=agenda, notifier=notifier,
                          attention=attention, issuer=issuer, profiles=profiles,
                          section=section, clock=now)
    reports = CommissionReports(docs, commission=commission, workshop=workshop, model=model,
                                notifier=notifier, issuer=issuer, section=section, clock=now)
    scheduler = composer.require(Scheduler).get
    brief = BriefService(
        docs, storage=storage, scheduler=scheduler, notifier=notifier,
        profiles=profiles, budget=composer.require(UsageBudget).get, model=model,
        agenda=agenda, governance=composer.require(GovernanceApi).get, followups=followups,
        attention=attention, issuer=issuer, section=section, clock=now)
    heartbeat = HeartbeatService(
        docs, souls=souls, storage=storage, memory=composer.require(MemoryApi).get, model=model,
        scheduler=scheduler, notifier=notifier, profiles=profiles, issuer=issuer,
        section=section, clock=now, presence=_optional_presence(composer))
    build = _turn_runner_factory(composer, section, docs=docs, souls=souls,
                                 attention=attention, followups=followups)
    runner: Callable[[], TurnRunner]
    if composer.v2_active():
        runner = _compose_v2_turns(composer, build, docs=docs).runner
    else:
        first = build()
        runner = lambda: first  # noqa: E731

    async def on_first_message(scope: Scope) -> None:
        """主人第一条消息后排好晨报与管家心跳。"""
        await brief.ensure_scheduled(scope)
        await heartbeat.ensure_scheduled(scope)

    service = ConversationService(
        docs, runner, blobs=storage, clock=now,
        ack_window_seconds=section.ack_window_seconds, issuer=issuer,
        on_first_message=on_first_message)
    composer.provide(ConversationApi, service)
    _register(composer, docs=docs, souls=souls, service=service)
    composer.add_worker(WORKER, service.run)

    async def ready(_: Composer) -> None:
        """启动时：把没办完的对话重新排队，给每位主人排好晨报与管家心跳。"""
        await service.recover()
        await brief.ensure_all()
        await heartbeat.ensure_all()

    composer.on_ready(ready)
    _subscribe_all(composer, brief=brief, followups=followups, reports=reports,
                   heartbeat=heartbeat)


class _V2Turns:
    """第二版：收尾时才造的一轮管家，同时交出 ``ScheduledTurns``（契约稿第 6.1、12.2 节）。

    扩展登记表在组合根收尾时才定（各线 ``composer.extend`` 与组合模块的先后无关），所以登记表、
    接在规划规则后面的几行与 ``TurnRunner`` 都在收尾回调里造一次。``StewardExtensions`` 实例没有
    每轮可变的状态（本轮的工具表放在 ``TurnState`` 里），各轮共用一个是安全的。
    """

    def __init__(self) -> None:
        """还没收尾：什么都没有。"""
        self._runner: TurnRunner | None = None
        self._extensions: StewardExtensions | None = None

    def settle(self, runner: TurnRunner, extensions: StewardExtensions) -> None:
        """收尾时交来造好的一轮管家与登记表。"""
        self._runner = runner
        self._extensions = extensions

    def runner(self) -> TurnRunner:
        """造好的一轮管家；收尾前取抛 ``RuntimeError``。"""
        if self._runner is None:
            raise RuntimeError("组合根还没收尾，一轮管家还没造好")
        return self._runner

    def extensions(self) -> StewardExtensions:
        """各轮共用的扩展登记表；收尾前取抛 ``RuntimeError``。"""
        if self._extensions is None:
            raise RuntimeError("组合根还没收尾，扩展登记表还没定")
        return self._extensions

    async def run(self, scope: Scope, *, commission_id: str, brief: str, source: str,
                  labels: Sequence[Label]) -> None:
        """办一件到点的事：转 ``TurnRunner.run_scheduled``。"""
        await self.runner().run_scheduled(scope, commission_id=commission_id, brief=brief,
                                           source=source, labels=labels)


def _turn_runner_factory(composer: Composer, section: StewardSection, *,
                         docs: StewardDocuments, souls: SoulService,
                         attention: StoredAttentionBudget,
                         followups: FollowUps) -> Callable[..., TurnRunner]:
    """接好一轮管家要的端口（组合时就 ``require``），交回造 ``TurnRunner`` 的函数。

    命令目录取组合根登记的命令，派命令经命令总线过闸；第二版开着时允许清单并上
    ``v2.butler_commands()``（目录仍只给 ``OWNER_DOMAIN``），管家派命令走第二版的来源。
    交回的函数收第二版的三个关键字参数（``extensions``、``planner_rules``、``research``）；
    不给时与第一版逐字相同。
    """
    v2 = composer.v2_active()
    bus = lambda: cast("CommandBus", composer.port(CommandBus))  # noqa: E731
    allow = section.butler_commands + composer.v2.butler_commands() if v2 \
        else section.butler_commands
    catalog = ToolCatalog(composer.commands, allow=allow)
    actions = ButlerActions(bus, catalog, v2=True) if v2 else ButlerActions(bus, catalog)
    memory = composer.require(MemoryApi).get
    vault = composer.require(VaultApi).get
    filing = Filing(actions=actions, bus=bus, vault=vault,
                    memory=memory, storage=composer.require(Storage).get, docs=docs)
    model = composer.require(ModelGateway).get
    reorganize = ReorganizeService(
        model=model, memory=memory, bus=bus, vault=vault, tier=section.model_tier)
    composer.provide(ReorganizeApi, reorganize)
    commission = composer.require(CommissionApi).get
    workshop = composer.require(WorkshopApi).get
    agenda = composer.require(AgendaApi).get
    profiles = composer.require(OwnerProfiles).get
    sources = composer.require(SourceDirectory).get

    # 搜索词的清洗依据与 N4 主动查证同一个来源（C1）：第二版开关关着也清洗
    policies = PolicySource(memory=memory, profiles=profiles)

    def build(**v2_kwargs: Any) -> TurnRunner:
        """造一轮管家；``v2_kwargs`` 是第二版的可选参数。"""
        return TurnRunner(
            docs=docs, souls=souls, filing=filing, actions=actions, catalog=catalog,
            model=model, commission=commission, workshop=workshop, agenda=agenda,
            memory=memory, web_search=_optional_web_search(composer), policies=policies,
            attention=attention,
            followups=followups, profiles=profiles, section=section,
            clock=clock_of(composer), sources=sources, bus=bus, reorganize=reorganize,
            **v2_kwargs)

    return build


def _compose_v2_turns(composer: Composer, build: Callable[..., TurnRunner], *,
                      docs: StewardDocuments) -> _V2Turns:
    """第二版：交出「主人说的」核对与 ``ScheduledTurns``，收尾时造登记表与一轮管家。"""
    turns = _V2Turns()

    def directory() -> OutboundDirectory | None:
        """认人用的通讯录；对外渠道没接（没人交出）时为 None，核对一律判不准。"""
        return cast("OutboundDirectory | None", composer.ports().get(OutboundDirectory))

    composer.provide(OwnerWords, StewardOwnerWords(docs=docs, directory=directory))
    composer.provide(ScheduledTurns, turns)

    def settle(c: Composer) -> None:
        """收尾：按登记好的扩展造登记表（名字重复、不合形状在这里就报），拼规则，造一轮管家。"""
        extensions = StewardExtensions(c.extensions(StewardExtension))
        rules = "\n".join(r for r in (planner_rules_v2(outbound=c.v2_active("outbound")),
                                       extensions.rules()) if r)
        runner = build(extensions=lambda: extensions, planner_rules=rules,
                       research=c.v2_active("research"))
        turns.settle(runner, extensions)

    composer.on_finish(settle)
    return turns


def _register(composer: Composer, *, docs: StewardDocuments, souls: SoulService,
              service: ConversationService) -> None:
    """登记命令（含反向命令）、查询与导出。"""
    undo = composer.require(UndoRegistry).get
    for spec in command_specs(souls=lambda: souls, docs=lambda: docs, undo=undo,
                              clock=clock_of(composer)):
        composer.register_command(spec)
    for query in query_specs(docs=lambda: docs, conversation=lambda: service,
                             souls=lambda: souls):
        composer.register_query(query)
    composer.register_exportable(StewardExportable(
        storage=composer.require(Storage).get, inventory=composer.require(OwnerInventory).get))


def _subscribe_all(composer: Composer, *, brief: BriefService, followups: FollowUps,
                   reports: CommissionReports, heartbeat: HeartbeatService) -> None:
    """事件处理器：晨报、管家心跳、跟进、匠人回报。"""
    _subscribe(composer, "workflow.TimerFired", brief.on_timer, "steward.brief")
    _subscribe(composer, "notify.SettingsChanged", brief.on_settings_changed, "steward.brief")
    _subscribe(composer, "workflow.TimerFired", heartbeat.on_timer, "steward.heartbeat")
    _subscribe(composer, "notify.SettingsChanged", heartbeat.on_settings_changed,
               "steward.heartbeat")
    _subscribe(composer, "steward.CommissionOverdue", followups.on_commission_overdue,
               "steward.followups")
    _subscribe(composer, "agenda.CommitmentDue", followups.on_commitment_due,
               "steward.followups")
    _subscribe(composer, "agenda.EventScheduled", followups.on_event_scheduled,
               "steward.followups")
    _subscribe(composer, "workshop.JobAccepted", reports.on_job_accepted, "steward.commissions")
    _subscribe(composer, "workshop.JobBlocked", reports.on_job_blocked, "steward.commissions")
    _subscribe(composer, "workshop.JobFailed", reports.on_job_failed, "steward.commissions")
