"""组合根里的查证（命令、后台、盯着、调研、HTTP 共用）：真闸门、真第二版总线、本线组合模块。

假的部分：间谍搜索 ``SpySearch``（记下每个出网的查询）、``FakeWebReader``（页面由用例给）、抽取模型
``PageModel``（页面正文写成「说法|取值」，取值为空写成「说法|」，不相关写成「-」）、``memory.record`` 与
``memory.confirm`` 的同名假命令（记下入参、标签，交回断言号）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ConfigDict

from server.composition import Composer, gate, import_event_modules, inquiry
from server.contexts.steward.extensions import ScheduledTurns
from server.contexts.steward.inquiry.adapters.permits import PERMIT_TTL, Permit, grant
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus, CommandResult, CommandSpec
from server.kernel.connectors.sources import Observation, SearchUnavailable, WebSearch
from server.kernel.connectors.web import WebReader
from server.kernel.events.ports import EventHandlerRegistry
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.models.ports import (
    ModelGateway,
    ModelNotConfigured,
    ModelResponse,
    UsageBudget,
    UsagePurpose,
)
from server.kernel.notify.ports import Notifier
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from tests.fakes.composition import fake_ports
from tests.fakes.scope import scope_for
from tests.fakes.web import FakeWebReader
from tests.server.test_v2_wiring import config

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.commands import CommandContext
    from server.kernel.connectors.web import WebReadRefused
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.memory import InMemoryEventBus
    from server.kernel.models.ports import ModelRequest
    from server.kernel.notify.ports import Notification
    from server.kernel.scope import Label, Scope
    from tests.fakes.models import FakeBudget
    from tests.fakes.notify import RecordingNotifier
    from tests.fakes.scheduler import FakeClock

OWNER = scope_for("own_a")
OTHER = scope_for("own_b")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
NOW = datetime(2026, 12, 4, 2, 0, tzinfo=UTC)  # 北京时间 10:00
MARKER = "@@EXT@@"
TURN = "msg_turn"
"""用例里「这一轮」的消息 id：许可记它，管家派命令的幂等键以它开头。"""
TOKEN = "tok_inline"
"""用例里本轮许可的令牌（``inline`` 要带对它）。"""


class SpySearch:
    """间谍搜索：查询 → 网址列表；记下每个出网的查询与标签；``unavailable`` 为真时抛搜索用不了。"""

    def __init__(self, results: dict[str, list[str]] | None = None) -> None:
        """预设结果（查询里含键就给这些网址）。"""
        self.results: dict[str, list[str]] = dict(results or {})
        self.queries: list[str] = []
        self.purposes: list[UsagePurpose] = []
        self.labels: list[tuple[Label, ...]] = []
        self.unavailable = False
        self.now = NOW

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """记下、交回含键的预设网址（摘要就是网址）。"""
        if self.unavailable:
            raise SearchUnavailable("off")
        self.queries.append(query)
        self.purposes.append(purpose)
        self.labels.append(tuple(labels or ()))
        urls = [u for key, found in self.results.items() if key in query for u in found]
        return [Observation("fake.web_search", u, "web", u, u, self.now, EXTERNAL_LABEL)
                for u in urls]


def page(url: str, text: str, at: datetime = NOW) -> Observation:
    """一页（正文写成「说法|取值」）。"""
    return Observation("web", url, "page", text, url, at, EXTERNAL_LABEL)


class PageModel:
    """抽取模型：页面正文「说法|取值」→ 相关；「-」→ 不相关；「BAD」→ 不合约定的输出。"""

    def __init__(self) -> None:
        """空调用记录。"""
        self.calls: list[tuple[ModelRequest, UsagePurpose, str | None]] = []

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """按页面正文给抽取结果。"""
        self.calls.append((request, purpose, commission_id))
        body = str(request.messages[-1]["content"]).split("<<<\n", 1)[1].rsplit("\n>>>", 1)[0]
        if body == "BOOM":
            raise ModelNotConfigured("还没配模型密钥")
        if body == "BAD":
            text = "不是 JSON"
        elif body == "-":
            text = json.dumps({"relevant": False, "statement": ""})
        else:
            statement, _, key = body.partition("|")
            text = json.dumps({"relevant": True, "statement": statement,
                               "value_key": key or None}, ensure_ascii=False)
        return ModelResponse(text=text, tool_calls=[], citations=[], usage=None)  # type: ignore[arg-type]

    async def provider(self, scope: Scope) -> Any:
        """用不到。"""
        raise AssertionError("用不到")


class RecordInput(BaseModel):
    """``memory.record`` 假命令的入参（宽松，记下原样）。"""

    model_config = ConfigDict(extra="allow")


@dataclass
class Memory:
    """假记忆命令记下的东西。"""

    records: list[tuple[dict[str, Any], tuple[Label, ...], str]] = field(default_factory=list)
    confirms: list[dict[str, Any]] = field(default_factory=list)


def memory_specs(mem: Memory) -> list[CommandSpec]:
    """``memory.record``、``memory.confirm`` 的同名假命令。"""

    async def record(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """记下，交回断言号。"""
        aid = f"mem_{len(mem.records) + 1}"
        mem.records.append((model.model_dump(), ctx.labels, scope.actor.kind))
        return CommandResult(ok=True, data={"id": aid})

    async def confirm(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """不该被调。"""
        mem.confirms.append(model.model_dump())
        return CommandResult(ok=True, data={})

    def one(name: str, handler: Any) -> CommandSpec:
        """一条假命令。"""
        return CommandSpec(name=name, input_model=RecordInput, handler=handler,
                           form=form_from_model(RecordInput, section="people"),
                           effect=EffectClass.OWNER_DOMAIN, title={"zh": name, "en": name},
                           change="create", undoable=False)

    return [one("memory.record", record), one("memory.confirm", confirm)]


class _NoTurns:
    """用不到到点的一轮。"""

    async def run(self, scope: Any, **kw: Any) -> None:
        """不该被调。"""
        raise AssertionError("不该触发到点的一轮")


@dataclass
class World:
    """组合好的一套。"""

    composer: Composer
    clock: FakeClock
    search: SpySearch
    pages: dict[str, Observation | WebReadRefused]
    model: PageModel
    memory: Memory
    dispatched: int = 0

    @property
    def bus(self) -> CommandBus:
        """命令总线。"""
        return cast("CommandBus", self.composer.port(CommandBus))

    @property
    def budget(self) -> FakeBudget:
        """假预算。"""
        return cast("FakeBudget", self.composer.port(UsageBudget))

    @property
    def notifier(self) -> RecordingNotifier:
        """记通知的假通知线。"""
        return cast("RecordingNotifier", self.composer.port(Notifier))

    @property
    def storage(self) -> Storage:
        """存储。"""
        return cast("Storage", self.composer.port(Storage))

    @property
    def scheduler(self) -> Any:
        """假调度器。"""
        return self.composer.port(Scheduler)

    async def idle(self) -> None:
        """等事件都分发完。"""
        events = cast("InMemoryEventBus", self.composer.port(EventHandlerRegistry))
        await events.idle()

    async def advance(self, seconds: float) -> None:
        """拨钟（触发到点的定时）并等分发完。"""
        await self.clock.advance(seconds)
        await self.idle()

    async def open(self, payload: dict[str, Any], *, scope: Scope = OWNER,
                   labels: tuple[Label, ...] | None = None) -> CommandResult:
        """派 ``inquiry.open`` 并等分发完。"""
        butler = scope.actor.kind != "owner"
        self.dispatched += 1
        key = f"{TURN}:inquiry.open:{self.dispatched}" if butler else None
        result = await self.bus.dispatch(scope, "inquiry.open", payload,
                                         labels=labels or (OWNER_LABEL,),
                                         origin=Origin.BUTLER_DRAFTED if butler else None,
                                         idempotency_key=key)
        await self.idle()
        return result

    async def permit(self, *, watch: bool = True, owner_text: str = "帮我盯着点",
                     people: tuple[str, ...] = ()) -> None:
        """写一份本轮的出网许可（扩展判成现在要查时写的那份）。"""
        await grant(self.storage, OWNER, Permit(owner_text=owner_text, people=people,
                                                watch=watch, expires_at=NOW + PERMIT_TTL,
                                                message_id=TURN, token=TOKEN))

    async def events(self, type_: str, scope: Scope = OWNER) -> list[EventEnvelope]:
        """某主人某种事件。"""
        return [e for e in await self.storage.read(scope) if e.type == type_]  # type: ignore[attr-defined]

    def sent(self, kind: str = "result") -> list[Notification]:
        """发给主人 A 的某种通知。"""
        return [n for owner, n, _ in self.notifier.sent if owner == "own_a" and n.kind == kind]


async def composed(*, results: dict[str, list[str]] | None = None,
                   pages: dict[str, Observation | WebReadRefused] | None = None,
                   inquiry_on: bool = True, search: bool = True, reader: bool = True,
                   segment: dict[str, Any] | None = None) -> World:
    """钉住时钟的组合根（时钟拨到 ``NOW``）。"""
    ports = fake_ports(v2=True)
    clock = cast("Any", ports[Scheduler]).clock
    cfg = config(v2=True, inquiry=inquiry_on)
    if segment:
        cfg = cfg.model_copy(update={"v2": cfg.v2.model_copy(update={
            "inquiry": cfg.v2.inquiry.model_copy(update=segment)})})
    spy = SpySearch(results)
    the_pages: dict[str, Observation | WebReadRefused] = dict(pages or {})
    model = PageModel()
    overrides: dict[type[Any], Any] = {WallClock: lambda: clock.now, ScheduledTurns: _NoTurns(),
                                       ModelGateway: model}
    if search:
        overrides[WebSearch] = spy
    if reader:
        overrides[WebReader] = FakeWebReader(the_pages)
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2, overrides=overrides)
    mem = Memory()
    world = World(composer, clock, spy, the_pages, model, mem)
    import_event_modules()
    gate.compose(composer)
    inquiry.compose(composer)
    for spec in memory_specs(mem):
        composer.register_command(spec)
    taken = set(composer.ports()) | composer.promised_ports()
    skip = {CommandBus, WebReader, WebSearch}
    for port_type, impl in ports.items():
        if port_type not in taken and port_type not in skip:
            composer.provide(port_type, impl)
    composer.finish()
    await clock.advance((NOW - clock.now).total_seconds())
    return world
