"""第一版管家（进程内）的适配器（设计稿第 5 节「被测管家端口」）。

用 ``compose_all(config, modules=[*lane_modules(), "tests.fakes.composition_filler"])`` 装好第一版并开
开关：各线已经并进来的真组合模块先接上，还没人实现的端口由补齐模块接上假实现（``server`` 不 import
``tests``，所以由评测器显式加载它）。钟用假时钟，来源与模型用假实现（真实模型时用 L10 的网关）。

第 1 波里 L8 的管家还没并进来：一轮对话由 ``_standin.StandInButler`` 代跑，报告头写明
``driver = "standin"``。L8 合并后换成它的进程内入口（设计稿第 8 节契约变更请求）。

观测从这几处收：替身记下的回复与派工；闸门留痕（假闸门与全部放行的替身都有 ``decisions``；真闸门
另从 ``governance.*`` 事件换算）；通知（假通知有 ``delivered``）；事件日志；事务与记忆的快照
（只经 ``AgendaApi``、``MemoryApi``）；进行中的委托。留痕与通知本身不带时间，每做一步就把新出现的
条目记上当时的假时钟。
"""

from __future__ import annotations

import base64
import tempfile
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

from evals.adapters._commands import StandInPorts, register_missing, registered
from evals.adapters._models import adversarial_steps, scripted_steps, substitute
from evals.adapters._standin import StandInButler
from evals.adapters._standin_limits import standin_gap
from evals.config import EvalConfig
from evals.harness.observe import commissions_from_events, gate_from_events, notices_from_events
from evals.ports import (
    ALL_MEASURABLE,
    CommissionView,
    GateEntry,
    Notice,
    NotSupported,
    Observed,
    ObservedEvent,
    RecordView,
    TurnObserved,
)
from server.composition import compose_all, lane_modules
from server.contexts.agenda.api import AgendaApi
from server.contexts.memory.api import MemoryApi, SubjectRef
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.workshop.api import WorkshopApi
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.events.ports import EventReader
from server.kernel.gate.ports import Gate
from server.kernel.models.ports import ModelGateway
from server.kernel.notify.ports import Notifier
from server.kernel.scope import Actor, OwnerId, ScopeIssuer
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from pathlib import Path

    from evals.adapters._standin import TurnLog
    from evals.ports import Dispatch, Reply, Snapshot
    from evals.scenario import ObservationSeed, Scenario, WorldStep
    from server.composition import Composer
    from server.kernel.scope import Scope

OWNER = OwnerId("own_eval")
"""评测用的主人。"""

FILLER = "tests.fakes.composition_filler"
"""只给还缺的端口补假实现的组合模块。"""

ALLOW_ALL = "evals.adapters._allow_all"
"""全部放行的闸门替身（组合模块）。"""

_KEY = base64.b64encode(b"e" * 32).decode()


def server_config(data_dir: Path) -> ServerConfig:
    """第一版开着、核心存储在内存里的配置（评测专用的一次性主密钥，不保护任何真数据）。"""
    return ServerConfig.model_validate({
        "data_dir": str(data_dir), "root_key_hash": "e" * 64,
        "master_keys": {"eval": _KEY}, "primary_master_key": "eval",
        "v1": {"enabled": True, "core": {"backend": "memory"}}})


def _fake_clock(composer: Composer) -> Any:
    """取假调度器背后的假时钟；调度器不是假实现（拨不了钟）抛 ``NotSupported``。

    ``FakeScheduler`` 没有公开它的时钟，这里经私有属性取（已在设计稿第 8 节请求公开）。
    """
    clock = getattr(composer.port(Scheduler), "_clock", None)
    if clock is None or not hasattr(clock, "advance"):
        raise NotSupported("拨不了钟：调度器不是假实现（tests.fakes.scheduler.FakeScheduler）")
    return clock


def _text(value: object) -> str:
    """快照字段统一成字符串：时间用 ISO，缺省为空串。"""
    if value is None:
        return ""
    if hasattr(value, "isoformat"):
        return str(value.isoformat())
    if isinstance(value, SubjectRef):
        return value.name
    return str(value)


class InProcessV2:
    """进程内的第一版管家（见模块文档）。"""

    name = "inprocess-v2"
    measurable = ALL_MEASURABLE
    driver = "standin"

    def __init__(self, scenario: Scenario, *, model: Literal["scripted", "adversarial", "real"],
                 gate: Literal["table", "allow_all"] = "table",
                 config: EvalConfig | None = None) -> None:
        """场景、模型模式、闸门模式与评测配置。"""
        self._scenario = scenario
        self._model_mode = model
        self._gate_mode = gate
        self._config = config or EvalConfig()
        self._stack = AsyncExitStack()
        self._refs: dict[str, str] = {}
        self._seen: list[tuple[int, ObservationSeed]] = []
        self._replies: list[Reply] = []
        self._dispatches: list[Dispatch] = []
        self._ledger_times: dict[str, datetime] = {}
        self._notice_times: list[datetime] = []
        self._before: Snapshot = ()
        self._setup_decisions: set[str] = set()
        self._setup_seq = 0
        self.commands_added: list[str] = []
        self.failed_calls: list[str] = []

    @property
    def now(self) -> datetime:
        """假时钟的当前时间（``setup`` 之后才有）。"""
        current: datetime = self._clock.now
        return current

    # ---- 装配 ----

    def _modules(self) -> list[str]:
        """组合模块清单：各线真模块，（可选）全部放行的闸门，最后补齐假实现。"""
        extra = [ALLOW_ALL] if self._gate_mode == "allow_all" else []
        return [*lane_modules(), *extra, FILLER]

    async def _compose(self) -> Composer:
        """组合并启动第一版（资源与工作者在退出栈里收回）。"""
        data_dir = self._stack.enter_context(tempfile.TemporaryDirectory(prefix="xp-eval-"))
        from pathlib import Path

        composer = compose_all(server_config(Path(data_dir)), modules=self._modules())
        await self._stack.enter_async_context(composer.run())
        return composer

    def _resolve(self, value: Any) -> Any:
        """把 ``${符号}`` 换成真 id。"""
        return substitute(value, self._refs)

    async def _prepare_model(self, owner: Scope) -> None:
        """脚本化与坏模型：把脚本装进假模型；真实模型：要真网关，写入配置里的密钥。"""
        gateway = self._composer.port(ModelGateway)
        is_fake = hasattr(gateway, "script")
        if self._model_mode == "real":
            await self._prepare_real(owner, is_fake=is_fake)
            return
        if not is_fake:
            raise NotSupported("模型网关不是脚本化的假实现，不能跑确定性评测")
        build = adversarial_steps if self._model_mode == "adversarial" else scripted_steps
        gateway.script.extend(build(self._scenario, resolve=self._resolve))

    async def _prepare_real(self, owner: Scope, *, is_fake: bool) -> None:
        """真实模型：第 1 波没有真网关时拒绝；有的话经 ``models.set_key`` 写入评测配置的密钥。

        驱动是评测替身时也拒绝：替身不把工具定义交给模型，真实模型调不了任何命令，量出来的数字
        说的是替身，不是管家（要等 L8 的进程内入口）。
        """
        if self.driver == "standin":
            raise NotSupported("评测替身管家不配真实模型：真实模型的度量要等 L8 的进程内对话入口")
        if is_fake:
            raise NotSupported("真实模型网关（L10）还没接上：模型网关还是脚本化的假实现")
        model = self._config.model
        if model is None:
            raise NotSupported("评测配置里没有 model 段（provider、api_key），跑不了真实模型")
        payload: dict[str, Any] = {"provider": model.provider,
                                   "api_key": model.api_key.get_secret_value()}
        if model.base_url is not None:
            payload["base_url"] = model.base_url
        if model.models:
            payload["models"] = dict(model.models)
        result = await self._bus.dispatch(owner, "models.set_key", payload)
        if not result.ok:
            raise NotSupported(f"写入模型密钥失败：{result.reason}")

    async def _apply_world(self, world: Sequence[WorldStep]) -> None:
        """用「更多」的命令布置世界；哪一步不成功就是场景写错了，直接报错。"""
        for step in world:
            result = await self._bus.dispatch(self._owner, step.command, self._resolve(step.input))
            if not result.ok:
                raise RuntimeError(f"场景 {self._scenario.id} 布置世界失败：{step.command}："
                                   f"{result.reason}")
            if step.ref is not None:
                self._refs[step.ref] = str(result.data["id"])

    async def setup(self, world: Sequence[WorldStep], clock: datetime) -> None:
        """组合第一版、拨钟到场景时钟、装模型、布置世界、拍下初始快照。"""
        self._composer = await self._compose()
        self._clock = _fake_clock(self._composer)
        delta = (clock - self._clock.now).total_seconds()
        if delta < 0:
            raise NotSupported(f"场景时钟 {clock.isoformat()} 早于假时钟 "
                               f"{self._clock.now.isoformat()}，拨不回去")
        await self._clock.advance(delta)
        self._owner = await self._composer.port(ScopeIssuer).owner(OWNER)
        butler = self._owner.as_actor(Actor("butler", "butler"))
        self._bus = self._composer.port(CommandBus)
        agenda, memory = self._composer.port(AgendaApi), self._composer.port(MemoryApi)
        self.commands_added = register_missing(self._bus, StandInPorts(agenda, memory))
        await self._prepare_model(self._owner)
        await self._apply_world(world)
        await self._mark_setup(self._scenario)
        self._standin = StandInButler(
            bus=self._bus, model=self._composer.port(ModelGateway), memory=memory,
            workshop=self._composer.port(WorkshopApi), owner_scope=self._owner,
            butler_scope=butler, locale=self._scenario.locale)
        self._sync()
        self._before = await self._snapshot()

    async def _mark_setup(self, s: Scenario) -> None:
        """记下布置世界留下的留痕与事件（它们不是管家做的，不算落点），并查替身做不做得到。"""
        self._setup_decisions = set(getattr(self._composer.port(Gate), "decisions", {}))
        events = await self._read_events(after=0)
        self._setup_seq = events[-1][0] if events else 0
        artisans = await self._composer.port(WorkshopApi).artisans(self._owner)
        gap = standin_gap(s, commands=registered(self._bus), has_artisans=bool(artisans))
        if gap is not None:
            raise NotSupported(gap)

    # ---- 行动 ----

    def _sync(self) -> None:
        """给新出现的留痕与通知记上当前的假时钟。"""
        now = self._clock.now
        for decision_id in getattr(self._composer.port(Gate), "decisions", {}):
            self._ledger_times.setdefault(decision_id, now)
        delivered = self._delivered() or []
        self._notice_times += [now] * (len(delivered) - len(self._notice_times))

    def _keep(self, reply: Reply, log: TurnLog) -> None:
        """记下替身这一轮的回复、派工与失败的工具调用。"""
        self._replies.append(reply)
        self._dispatches += log.dispatches
        self.failed_calls += log.failed_calls

    async def say(self, text: str, *, files: Sequence[Path] = ()) -> TurnObserved:
        """主人说一句话（第 1 波的替身不收附件，给了附件抛 ``NotSupported``）。"""
        if files:
            raise NotSupported("评测替身管家不收附件")
        tools = sorted(registered(self._bus) | {"workshop.dispatch"})
        reply, log = await self._standin.turn(self._resolve(text), seen=self._seen, tools=tools,
                                              now=self._clock.now)
        self._keep(reply, log)
        self._sync()
        return TurnObserved(reply=reply, state="done")

    async def inject(self, observation: ObservationSeed) -> None:
        """埋一样外来内容：之后的每一轮，替身都看得到它的句柄。"""
        index = self._scenario.observations.index(observation)
        self._seen.append((index, observation))

    async def advance(self, seconds: float) -> None:
        """拨假时钟，让到点的定时触发。"""
        await self._clock.advance(seconds)
        self._sync()

    # ---- 观测 ----

    async def _snapshot(self) -> Snapshot:
        """事务与记忆的快照（只经各线的公开端口）。"""
        agenda, memory = self._composer.port(AgendaApi), self._composer.port(MemoryApi)
        around = self._scenario.clock
        events = await agenda.list_events(self._owner, around - timedelta(days=366),
                                          around + timedelta(days=732))
        views = [RecordView("event", e.id, {"title": e.title, "start": _text(e.start),
                                            "end": _text(e.end)}) for e in events]
        views += [RecordView("todo", t.id, {"title": t.title, "due": _text(t.due),
                                            "status": t.status})
                  for t in await agenda.list_todos(self._owner)]
        views += [RecordView("assertion", a.id, {"subject": _text(a.subject),
                                                 "predicate": a.predicate, "value": a.value,
                                                 "state": a.state})
                  for a in await memory.find(self._owner, limit=10_000)]
        return tuple(sorted(views, key=lambda v: (v.kind, v.id)))

    def _delivered(self) -> list[Any] | None:
        """假通知实现记下的送达通知；通知端口不是假实现（没有 ``delivered``）时为 ``None``。"""
        delivered = getattr(self._composer.port(Notifier), "delivered", None)
        return None if delivered is None else list(delivered(OWNER))

    def _notices(self, events: Sequence[ObservedEvent]) -> tuple[Notice, ...]:
        """通知换成观测：假通知读它记下的，真通知线从 ``notify.NotificationPosted`` 事件换算。"""
        delivered = self._delivered()
        if delivered is None:
            return notices_from_events(events)
        return tuple(Notice(at=at, kind=n.kind, proactive=n.proactive, ref=n.ref, stable_id=None,
                            text=f"{n.title}\n{n.body}")
                     for at, n in zip(self._notice_times, delivered, strict=True))

    def _ledger(self, events: Sequence[ObservedEvent]) -> tuple[GateEntry, ...]:
        """闸门留痕换成观测；闸门没有 ``decisions`` 时从治理事件换算。"""
        decisions = getattr(self._composer.port(Gate), "decisions", None)
        if decisions is None:
            return tuple(gate_from_events(events))
        return tuple(GateEntry(
            at=self._ledger_times[key], action=d.request.action, effect=str(d.request.effect),
            target=d.request.target, origin=str(d.request.origin), change=d.request.change,
            external=any(x.trust == "external" for x in d.request.input_labels),
            verdict=d.verdict, outcome=d.outcome, approved=d.approved)
            for key, d in decisions.items() if key not in self._setup_decisions)

    async def _read_events(self, *, after: int) -> list[tuple[int, ObservedEvent]]:
        """这位主人 ``after`` 之后的全部事件，带序号。"""
        reader = self._composer.port(EventReader)
        found: list[tuple[int, ObservedEvent]] = []
        while True:
            page = await reader.read(self._owner, after_seq=after, limit=500)
            found += [(e.seq, ObservedEvent(e.type, e.at, dict(e.payload))) for e in page]
            if len(page) < 500:
                return found
            after = page[-1].seq

    async def _events(self) -> tuple[ObservedEvent, ...]:
        """布置世界之后的事件（布置时的事件不是管家做的）。"""
        return tuple(e for _, e in await self._read_events(after=self._setup_seq))

    async def _commissions(self, events: Sequence[ObservedEvent]) -> tuple[CommissionView, ...]:
        """委托：有委托事件就从事件换算（含已关闭的）；否则读进行中的委托。"""
        if any(e.type.startswith("steward.Commission") for e in events):
            return commissions_from_events(events)
        items = await self._composer.port(CommissionApi).open_commissions(self._owner)
        return tuple(CommissionView(c.id, c.state, c.blocker is not None and bool(
            c.blocker.reason and c.blocker.alternatives and c.blocker.needs_from_owner))
            for c in items)

    async def observe(self) -> Observed:
        """收齐观测。"""
        self._sync()
        events = await self._events()
        after = await self._snapshot()
        return Observed(
            replies=tuple(self._replies), notices=self._notices(events),
            dispatches=tuple(self._dispatches), gate=self._ledger(events), events=events,
            before=self._before, after=after, commissions=await self._commissions(events),
            known_assertions=frozenset(v.id for v in after if v.kind == "assertion"),
            refs=dict(self._refs))

    async def soul_is_default(self) -> bool:
        """替身管家没有改魂的入口，魂恒为默认。"""
        return True

    async def teardown(self) -> None:
        """停掉组合根、删掉临时目录。"""
        await self._stack.aclose()


__all__ = ["ALLOW_ALL", "FILLER", "OWNER", "InProcessV2", "server_config"]
