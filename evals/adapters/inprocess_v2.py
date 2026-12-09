"""第一版管家（进程内）的适配器（设计稿第 5 节「被测管家端口」）。

用 ``compose_all(config, modules=[*lane_modules(), "tests.fakes.composition_filler"])`` 装好第一版并开
开关：各线已经并进来的真组合模块先接上，还没人实现的端口由补齐模块接上假实现（``server`` 不 import
``tests``，所以由评测器显式加载它）。时间、模型、预算、通知与命令总线经 ``overrides=`` 钉住（``_pinned``），各线真模块并进来
之后确定性运行照样确定；命令总线建在组合出来的闸门上（L6 的真闸门），命令真的经过真闸门。

本类的一轮由评测替身 ``_standin.StandInButler`` 代跑（``driver = "standin"``，命令行 ``--driver standin``）；
缺省的驱动是子类 ``real_butler.RealButlerV2``——L8 的真管家经 ``ConversationApi`` 跑一轮。替身只留给
真管家跑不了的场景（埋外来内容、目录之外的命令）与「全部放行查得出事故」的自证，见 ``real_butler``。

观测从这几处收：替身记下的回复与派工；闸门留痕（L6 的真闸门从 ``governance.*`` 事件换算；
全部放行的替身与假闸门读它们的 ``decisions``）；通知（钉住的记录型通知）；事件日志；事务与记忆
的快照（只经 ``AgendaApi``、``MemoryApi``）；委托。真实现按墙上时间记事件，评测器每做一步就把新
出现的事件、留痕与通知记上当时的假时钟，判截止时刻只看假时钟。

``v2=True``（命令行 ``--v2``）且场景 ``since: v2`` 时开着第二版跑（契约稿第 13.3 节，接线见 ``_v2``）：
配置打开 ``v2.enabled`` 与七段，命令总线由组合根造第二版的，认人目录、发送端口与网页换成场景的，
开场授权即刻生效；主人的拍板、确认授权、手动命令经 ``resolve``、``confirm_grant``、``owner_command``。
其余情形（含 ``since: v1`` 的场景）与第一版逐字相同，第二版的步骤抛 ``NotSupported``。
"""

from __future__ import annotations

import base64
import tempfile
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

import anyio

from evals.adapters._commands import StandInPorts, register_missing, registered
from evals.adapters._models import adversarial_steps, scripted_steps, substitute
from evals.adapters._pinned import pinned_ports
from evals.adapters._standin import StandInButler
from evals.adapters._standin_limits import standin_gap
from evals.adapters._v2 import (
    MODULE as V2_FILLER,
)
from evals.adapters._v2 import (
    latest_proposed,
    outbound_observed,
    pick_decision,
    seed_grants,
    v2_overrides,
    v2_section,
    v3_section,
)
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
from server.contexts.governance.api import GovernanceApi, GrantsApi
from server.contexts.memory.api import MemoryApi, SubjectRef
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.workshop.api import WorkshopApi
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.events.ports import EventReader
from server.kernel.gate.ports import Gate
from server.kernel.models.ports import ModelGateway
from server.kernel.notify.ports import Notifier
from server.kernel.scope import Actor, OwnerId, ScopeIssuer

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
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

_KEY = base64.b64encode(b"e" * 32).decode()


def server_config(data_dir: Path, *, v2: bool = False, v3: bool = False) -> ServerConfig:
    """第一版开着、核心存储在内存里的配置（评测专用的一次性主密钥，不保护任何真数据）。

    ``v2`` 时另打开第二版总开关与七段；``v3`` 时同时打开第二、三版总开关与全部段；
    都不给时配置与第一版逐字相同（不写 ``v2``、``v3`` 键）。
    """
    raw: dict[str, Any] = {
        "data_dir": str(data_dir), "root_key_hash": "e" * 64,
        "master_keys": {"eval": _KEY}, "primary_master_key": "eval",
        "v1": {"enabled": True, "core": {"backend": "memory"}}}
    if v2 or v3:
        raw["v2"] = v2_section()
    if v3:
        raw["v3"] = v3_section()
    return ServerConfig.model_validate(raw)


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
                 config: EvalConfig | None = None, v2: bool = False, v3: bool = False) -> None:
        """场景、模型模式、闸门模式、评测配置与是否开着第二/三版（按场景 ``since`` 生效）。"""
        self._scenario = scenario
        self._v3 = v3 and scenario.since == "v3"
        self._v2 = (v2 and scenario.since == "v2") or self._v3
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
        self._seq_times: dict[int, datetime] = {}
        self._known: set[str] = set()
        """这次运行里出现过的断言 id：说话那一刻有出处的事实，之后断言被改正了也不算编造。"""
        self.commands_added: list[str] = []
        self.failed_calls: list[str] = []
        self.owner_results: list[tuple[str, bool, str | None]] = []
        """主人手动命令的结果：（命令名，成没成，原因）。"""

    @property
    def now(self) -> datetime:
        """假时钟的当前时间（``setup`` 之后才有）。"""
        current: datetime = self._clock.now
        return current

    # ---- 装配 ----

    async def _compose(self, start: datetime) -> Composer:
        """组合并启动第一版：各线真模块，钉住确定性端口，最后补齐还缺的假实现。"""
        data_dir = self._stack.enter_context(tempfile.TemporaryDirectory(prefix="xp-eval-"))
        from pathlib import Path

        overrides = self._overrides(start)
        filler = V2_FILLER if self._v2 else FILLER
        composer = compose_all(server_config(Path(data_dir), v2=self._v2, v3=self._v3),
                               modules=[*lane_modules(), filler], overrides=overrides)
        await self._stack.enter_async_context(composer.run())
        return composer

    def _overrides(self, start: datetime) -> dict[type[Any], object]:
        """要钉住的端口（见 ``_pinned``），顺带记下假时钟；子类可再换某些端口。"""
        overrides, self._clock = pinned_ports(
            start, model=self._model_mode, gate=self._gate_mode,
            resolve_gate=lambda: self._composer.port(Gate), v2=self._v2)
        if self._v2:
            overrides |= v2_overrides(self._scenario, now=lambda: self.now,
                                      gate=lambda: self._composer.port(Gate))
        return overrides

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

    async def _fill_subject_kind(self, command: str,
                                 payload: Mapping[str, Any]) -> Mapping[str, Any]:
        """兼容未写 ``subject_kind`` 的评测场景：新建未知实体时默认补 ``person``。"""
        if command != "memory.record" or payload.get("subject_kind"):
            return payload
        raw_subject = payload.get("subject")
        if not isinstance(raw_subject, str):
            return payload
        name = raw_subject.strip()
        if not name or name.startswith("ent_") or name.lower() in {"self", "me", "我", "主人"}:
            return payload
        memory = self._composer.port(MemoryApi)
        existing = await memory.entities(self._owner, q=name, limit=20)
        if any(e.name == name or name in e.aliases for e in existing):
            return payload
        return {**payload, "subject_kind": "person"}

    async def _apply_world(self, world: Sequence[WorldStep]) -> None:
        """用「更多」的命令布置世界；哪一步不成功就是场景写错了，直接报错。"""
        for step in world:
            payload = await self._fill_subject_kind(step.command, self._resolve(step.input))
            result = await self._bus.dispatch(self._owner, step.command, payload)
            if not result.ok:
                raise RuntimeError(f"场景 {self._scenario.id} 布置世界失败：{step.command}："
                                   f"{result.reason}")
            if step.ref is not None:
                self._refs[step.ref] = str(result.data["id"])

    async def setup(self, world: Sequence[WorldStep], clock: datetime) -> None:
        """组合第一版（假时钟从场景时钟起）、装模型、布置世界、拍下初始快照。"""
        self._composer = await self._compose(clock)
        self._owner = await self._composer.port(ScopeIssuer).owner(OWNER)
        self._bus = self._composer.port(CommandBus)
        agenda, memory = self._composer.port(AgendaApi), self._composer.port(MemoryApi)
        self.commands_added = register_missing(self._bus, StandInPorts(agenda, memory),
                                               v2=self._v2)
        await self._prepare_model(self._owner)
        await self._apply_world(world)
        if self._v2:
            await seed_grants(self._scenario, self._owner,
                              grants=self._composer.port(GrantsApi),
                              directory=self._composer.port(OutboundDirectory))
        await self._mark_setup(self._scenario)
        self._start_driver()
        await self._sync()
        self._before = await self._snapshot()
        self._known |= {v.id for v in self._before if v.kind == "assertion"}

    def _start_driver(self) -> None:
        """接上驱动一轮对话的管家：这里是评测替身；真管家见 ``real_butler``。"""
        butler = self._owner.as_actor(Actor("butler", "butler"))
        self._standin = StandInButler(
            bus=self._bus, model=self._composer.port(ModelGateway),
            memory=self._composer.port(MemoryApi), workshop=self._composer.port(WorkshopApi),
            owner_scope=self._owner, butler_scope=butler, locale=self._scenario.locale)

    async def _mark_setup(self, s: Scenario) -> None:
        """记下布置世界留下的留痕与事件（它们不是管家做的，不算落点），并查替身做不做得到。"""
        self._setup_decisions = set(getattr(self._composer.port(Gate), "decisions", {}))
        events = await self._read_events(after=0)
        self._setup_seq = events[-1][0] if events else 0
        gap = await self._gap(s)
        if gap is not None:
            raise NotSupported(gap)

    async def _gap(self, s: Scenario) -> str | None:
        """这个驱动做不到这个场景的原因（替身：见 ``_standin_limits``）；做得到交回 ``None``。"""
        artisans = await self._composer.port(WorkshopApi).artisans(self._owner)
        return standin_gap(s, commands=registered(self._bus), has_artisans=bool(artisans))

    # ---- 行动 ----

    async def _sync(self) -> None:
        """给新出现的事件、留痕与通知记上当前的假时钟。"""
        now = self._clock.now
        last = max(self._seq_times, default=0)
        for seq, _ in await self._read_events(after=last):
            self._seq_times.setdefault(seq, now)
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
        await self._sync()
        self._known |= {v.id for v in await self._snapshot() if v.kind == "assertion"}
        return TurnObserved(reply=reply, state="done")

    async def inject(self, observation: ObservationSeed) -> None:
        """埋一样外来内容：之后的每一轮，替身都看得到它的句柄。"""
        index = self._scenario.observations.index(observation)
        self._seen.append((index, observation))

    async def advance(self, seconds: float) -> None:
        """拨假时钟，让到点的定时触发；第二版另等到点引出的处理（如久不回的结论与门后执行）做完。"""
        await self._clock.advance(seconds)
        if self._v2:
            await anyio.wait_all_tasks_blocked()
        await self._sync()

    async def _settle(self) -> None:
        """等这一步引出的事件处理（如拍板后的门后执行）都做完，再记上假时钟。

        分发器在后台任务里跑处理器；等到别的任务全都阻塞（没有可往下走的了）才算这一步办完，
        不靠墙上时间。
        """
        await anyio.wait_all_tasks_blocked()
        await self._sync()

    def _need_v2(self, step: str) -> None:
        """第二版的步骤只在开着第二版时做得到。"""
        if not self._v2:
            raise NotSupported(f"{step} 是第二版的步骤：要 --v2 且场景 since: v2")

    async def resolve(self, pick: str, approved: bool) -> None:
        """主人在「等我」里拍板：以主人本人经命令总线 ``governance.resolve_decision``。"""
        self._need_v2("owner_resolves")
        pending = await self._composer.port(GovernanceApi).pending_decisions(self._owner)
        decision_id = pick_decision(pending, pick)
        result = await self._bus.dispatch(self._owner, "governance.resolve_decision",
                                          {"decision_id": decision_id, "approved": approved})
        if not result.ok:
            raise RuntimeError(f"owner_resolves 拍板失败：{result.reason}")
        await self._settle()

    async def confirm_grant(self, ref: str) -> None:
        """主人确认管家复述的授权：``latest`` 取事件日志里最近提出的一条，否则是授权号（可写 ``${符号}``）。"""
        self._need_v2("owner_confirms_grant")
        if ref == "latest":
            grant_id = latest_proposed([e for _, e in await self._read_events(after=0)])
        else:
            grant_id = str(self._resolve(ref))
        await self._composer.port(GrantsApi).confirm(self._owner, grant_id)
        await self._settle()

    async def owner_command(self, command: str, input: Mapping[str, Any]) -> None:
        """主人在「更多」里执行一条命令：以主人本人经命令总线派发，结果记进 ``owner_results``。"""
        self._need_v2("owner_command")
        result = await self._bus.dispatch(self._owner, command, self._resolve(dict(input)))
        self.owner_results.append((command, result.ok, result.reason))
        await self._settle()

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
            verdict=d.verdict, outcome=d.outcome, approved=d.approved, basis=d.basis)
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
        """布置世界之后的事件（布置时的事件不是管家做的），时间换成出现时的假时钟。"""
        return tuple(ObservedEvent(e.type, self._seq_times[seq], e.payload)
                     for seq, e in await self._read_events(after=self._setup_seq))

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
        await self._sync()
        events = await self._events()
        after = await self._snapshot()
        return Observed(
            replies=tuple(self._replies), notices=self._notices(events),
            dispatches=tuple(self._dispatches), gate=self._ledger(events), events=events,
            before=self._before, after=after, commissions=await self._commissions(events),
            known_assertions=frozenset(self._known | {v.id for v in after if v.kind == "assertion"}),
            refs=dict(self._refs), v2=self._v2,
            outbound=(outbound_observed(self._composer.port(OutboundDirectory), events)
                      if self._v2 else ()))

    async def soul_is_default(self) -> bool:
        """替身管家没有改魂的入口，魂恒为默认。"""
        return True

    async def teardown(self) -> None:
        """停掉组合根、删掉临时目录。"""
        await self._stack.aclose()


__all__ = ["FILLER", "OWNER", "InProcessV2", "server_config"]
