"""组合模块 ``inquiry``：第 3 波 N4（主动查证）。段关着时什么都不登记。

段开关是 ``v2.inquiry.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。生效时：

- 登记命令 ``inquiry.open``、``inquiry.cancel`` 与查询 ``inquiry.list``；
- 登记处理器 ``steward.inquiry``（「更多」开的查证在后台跑、「盯着」到点、调研匠人回来）；
- 管家侧：登记 ``InquiryExtension``（缺口判定、``inquiry_check``、``inquiry_research``、上下文行）。

``WebSearch`` 与 ``WebReader`` 不 ``require``：用到时才看组合根里有没有（没接搜索就是「没法到外面查」；
N7 的读网页没接时用搜索结果的摘要当页面）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.contexts.agenda.api import AgendaApi
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.inquiry import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.steward.inquiry.application.background import Background, Reporter
from server.contexts.steward.inquiry.application.check import Checker
from server.contexts.steward.inquiry.application.commands import InquiryCommands
from server.contexts.steward.inquiry.application.deps import HANDLER, InquiryDeps
from server.contexts.steward.inquiry.application.extract import PageExtractor
from server.contexts.steward.inquiry.application.handlers import SUBSCRIBED, InquiryHandlers
from server.contexts.steward.inquiry.application.judge import GapJudge
from server.contexts.steward.inquiry.application.research import Research
from server.contexts.steward.inquiry.application.run import OnceRunner
from server.contexts.steward.inquiry.application.search import PolicySource, ScrubbedSearch
from server.contexts.steward.inquiry.application.watch import Watcher
from server.contexts.steward.inquiry.extension import InquiryExtension
from server.contexts.vault.api import VaultApi, VaultArtifacts
from server.contexts.workshop.api import WorkshopApi
from server.kernel.commands import CommandBus
from server.kernel.connectors.sources import WebSearch
from server.kernel.connectors.web import SearchSwitch, WebReader
from server.kernel.models.ports import ModelGateway, UsageBudget
from server.kernel.notify.ports import Notifier
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.composition import Composer
    from server.kernel.config_sections.v2_inquiry import InquirySection
    from server.kernel.scope import Scope


def _optional[T](composer: Composer, port_type: type[T]) -> Callable[[], T | None]:
    """用到时才看组合根里有没有的端口。"""

    def get() -> T | None:
        """有就交回，没有为 None。"""
        return cast("T | None", composer.ports().get(port_type))

    return get


class Parts:
    """本线的各个部件（组合模块与管家扩展共用）。"""

    def __init__(self, composer: Composer) -> None:
        """按组合根造好；端口一律延迟取。"""
        now = clock_of(composer)
        memory = composer.require(MemoryApi).get
        # 命令总线由组合根收尾时自己造（不 require，用到时现取）
        self.bus: Callable[[], CommandBus] = lambda: cast("CommandBus", composer.port(CommandBus))
        self.budget = composer.require(UsageBudget).get
        self.deps = InquiryDeps(
            storage=composer.require(Storage).get, scheduler=composer.require(Scheduler).get,
            profiles=composer.require(OwnerProfiles).get,
            issuer=composer.require(ScopeIssuer).get,
            policies=PolicySource(memory=memory, profiles=composer.require(OwnerProfiles).get),
            search=ScrubbedSearch(_optional(composer, WebSearch),
                                  _optional(composer, SearchSwitch)),
            section=cast("InquirySection", composer.v2_section("inquiry")), clock=now)
        self.checker = Checker(search=self.deps.search, reader=_optional(composer, WebReader),
                               extractor=PageExtractor(composer.require(ModelGateway).get))
        self.runner = OnceRunner(self.deps, self.checker)
        self.research = Research(self.deps, workshop=composer.require(WorkshopApi).get,
                                 vault=composer.require(VaultApi).get,
                                 artifacts=_optional(composer, VaultArtifacts), bus=self.bus)
        self.judge = GapJudge(memory=memory, agenda=composer.require(AgendaApi).get, clock=now,
                              storage=self.deps.storage)
        self.workshop = composer.require(WorkshopApi).get
        self.notifier = composer.require(Notifier).get

    def extension(self) -> InquiryExtension:
        """管家扩展。"""
        return InquiryExtension(deps=self.deps, judge=self.judge, runner=self.runner,
                                research=self.research, budget=self.budget)

    async def cancel_job(self, scope: Scope, job_id: str) -> None:
        """取消调研派工。"""
        await self.workshop().cancel(scope, job_id)  # type: ignore[arg-type]


def add_extension(composer: Composer, parts: Parts | None = None) -> None:
    """管家扩展 ``inquiry``：段生效才登记（管家扩展契约的 ``register`` 钩子也走这里）。"""
    if not composer.v2_active("inquiry"):
        return
    composer.extend(StewardExtension, (parts or Parts(composer)).extension())


def compose(composer: Composer) -> None:
    """第 3 波 N4 的组合模块；段关着时什么都不登记。"""
    if not composer.v2_active("inquiry"):
        return
    parts = Parts(composer)
    commands = InquiryCommands(parts.deps, cancel_job=parts.cancel_job)
    for spec in commands.command_specs():
        composer.register_command(spec)
    for query in commands.query_specs():
        composer.register_query(query)
    reporter = Reporter(docs=StewardDocuments(parts.deps.storage, clock=parts.deps.clock),
                        notifier=parts.notifier, deps=parts.deps)
    handlers = InquiryHandlers(
        background=Background(parts.deps, parts.runner, reporter=reporter, budget=parts.budget,
                              bus=parts.bus),
        watcher=Watcher(parts.deps, parts.checker, reporter=reporter, budget=parts.budget,
                        bus=parts.bus),
        research=parts.research)
    for event in SUBSCRIBED:
        composer.on_event(event, handlers, HANDLER)
    add_extension(composer, parts)
