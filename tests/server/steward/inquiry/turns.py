"""真的一轮管家里的查证扩展：L8 的一轮（``turn_rig``）加本线的命令、扩展与事件处理器。

搜索用 ``SpySearch``（``search=False`` 时不接），读网页用 ``FakeWebReader``，抽取用 ``PageModel``（与规划用的
脚本模型分开），记忆命令用同名假命令（``composed.memory_specs``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.extensions import StewardExtensions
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
from server.contexts.vault.api import ArtifactInfo
from server.contexts.workshop.api import ArtisanInfo
from server.kernel.config_sections.v2_inquiry import InquirySection
from server.kernel.scope import EXTERNAL_LABEL, ScopeIssuer
from tests.fakes.web import FakeWebReader
from tests.fakes.workshop import FakeWorkshop
from tests.server.steward.inquiry.composed import Memory, PageModel, SpySearch, memory_specs
from tests.server.steward.turn_rig import A, rig

if TYPE_CHECKING:
    from server.kernel.connectors.sources import Observation
    from server.kernel.connectors.web import WebReadRefused
    from server.kernel.events.envelope import EventEnvelope
    from tests.server.steward.turn_rig import Rig

RESEARCHER = ArtisanInfo("researcher", "调研匠人", "公开信息调研", ("md",),
                         ("md", "html", "docx", "json"), "1", tools=("web_search", "web_read"))


class FakeArtifacts:
    """成果目录的假件：成果号 → 成果。"""

    def __init__(self) -> None:
        """空目录。"""
        self.items: dict[str, ArtifactInfo] = {}

    async def artifact(self, scope: Any, artifact_id: str) -> ArtifactInfo:
        """取一份成果。"""
        return self.items[artifact_id]

    async def put(self, r: Rig, name: str, data: bytes) -> str:
        """存一份成果进资料库，交回成果号。"""
        ref = await r.w.vault.store(A, name, data, "application/json", label=EXTERNAL_LABEL)
        aid = f"art_{len(self.items) + 1}"
        self.items[aid] = ArtifactInfo(
            id=aid, file_id=ref.id, version=ref.version, name=name,
            content_type="application/json", job_id="job_1", commission_id=None,
            artisan_id="researcher", created_at=r.w.clock.now, versions=(ref,))
        return aid


@dataclass
class Bits:
    """接好的一套与它的假件。"""

    r: Rig
    spy: SpySearch
    model: PageModel
    memory: Memory
    ext: InquiryExtension
    reader: FakeWebReader
    artifacts: FakeArtifacts

    async def events(self, type_: str) -> list[EventEnvelope]:
        """主人 A 某种事件。"""
        found: list[EventEnvelope] = await self.r.w.storage.read(A, types=[type_])  # type: ignore[attr-defined]
        return found

    async def inquiries(self) -> list[dict[str, Any]]:
        """主人 A 的全部查证。"""
        return list((await self.r.w.bus.query(A, "inquiry.list", {}))["inquiries"])


def make_extension(r: Rig, spy: SpySearch | None, reader: FakeWebReader, model: PageModel,
                   section: InquirySection, artifacts: FakeArtifacts | None = None
                   ) -> tuple[InquiryExtension, InquiryDeps, Research]:
    """在 ``turn_rig`` 的世界上造本线的扩展。"""
    w = r.w
    now = lambda: w.clock.now  # noqa: E731
    issuer: Any = w.ports[ScopeIssuer]
    deps = InquiryDeps(
        storage=lambda: w.storage, scheduler=lambda: w.scheduler, profiles=lambda: w.profiles,
        issuer=lambda: issuer, policies=PolicySource(memory=lambda: w.memory,
                                                     profiles=lambda: w.profiles),
        search=ScrubbedSearch(lambda: spy), section=section, clock=now)
    checker = Checker(search=deps.search, reader=lambda: reader,
                      extractor=PageExtractor(lambda: model))  # type: ignore[arg-type,return-value]
    research = Research(deps, workshop=lambda: w.workshop, vault=lambda: w.vault,
                        artifacts=lambda: artifacts, bus=lambda: w.bus)  # type: ignore[arg-type,return-value]
    ext = InquiryExtension(deps=deps, judge=GapJudge(memory=lambda: w.memory,
                                                     agenda=lambda: w.agenda, clock=now,
                                                     storage=deps.storage),
                           runner=OnceRunner(deps, checker), research=research,
                           budget=lambda: w.budget)
    return ext, deps, research


def turn_world(*, results: dict[str, list[str]] | None = None,
               pages: dict[str, Observation | WebReadRefused] | None = None,
               search: bool = True, section: InquirySection | None = None) -> Bits:
    """一轮管家加本线（扩展、命令、事件处理器）。"""
    spy = SpySearch(results)
    reader = FakeWebReader(dict(pages or {}))
    model = PageModel()
    holder: dict[str, Any] = {}
    r = rig(extensions=lambda: holder["exts"])
    r.w.workshop = FakeWorkshop(r.w.storage, artisans=[RESEARCHER])  # type: ignore[arg-type]
    arts = FakeArtifacts()
    ext, deps, research = make_extension(r, spy if search else None, reader, model,
                                         section or InquirySection(), arts)
    holder["exts"] = StewardExtensions([ext])
    commands = InquiryCommands(deps)
    for spec in commands.command_specs():
        r.w.bus.register(spec)
    for query in commands.query_specs():
        r.w.bus.register_query(query)
    mem = Memory()
    for spec in memory_specs(mem):
        r.w.bus.register(spec)
    reporter = Reporter(docs=StewardDocuments(lambda: r.w.storage, clock=deps.clock),
                        notifier=lambda: r.w.notifier, deps=deps)
    runner = OnceRunner(deps, Checker(search=deps.search, reader=lambda: reader,
                                      extractor=PageExtractor(lambda: model)))  # type: ignore[arg-type,return-value]
    handlers = InquiryHandlers(
        background=Background(deps, runner, reporter=reporter, budget=lambda: r.w.budget,
                              bus=lambda: r.w.bus),
        watcher=Watcher(deps, runner._checker, reporter=reporter, budget=lambda: r.w.budget,
                        bus=lambda: r.w.bus),
        research=research)
    for event in SUBSCRIBED:
        r.w.events.on(event, handlers, name=HANDLER)
    r.search = spy if search else None  # type: ignore[assignment]
    return Bits(r, spy, model, mem, ext, reader, arts)
