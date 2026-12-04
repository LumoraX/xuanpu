"""管家扩展点的契约（W3-0 契约稿第 6.1、11.1 节；W3-0b 计划 Task 14）。

``StewardExtensionContract`` 由每个管家扩展的测试继承：本线用 ``tests/fakes/steward_extension.py``
的 ``ProbeExtension`` 跑一遍（``tests/server/steward/test_extension_contract.py``），N1–N5 各自混入
真扩展。钩子：

- ``make_extension()``：造一个待测的扩展；
- ``register(composer)``：这条线的组合模块登记扩展的那一步（段生效才 ``composer.extend``）；
- ``segment``：这条线的配置段名（``test_off_when_segment_off`` 把它关掉）；
- ``sample_call()``：一个合法的工具调用（工具名，入参），用来验证 ``handle``；
- ``expects_candidate``：``sample_call`` 是否会加一条候选（为真时断言注意力预算推出了它）。

装配用管家线的 ``turn_rig``，命令总线换成第二版的（``TableGate`` 第二版表、内存暂存），另登记一个
派对外示例命令的 ``SenderExtension``，供「到点办的事」的两例验证 OC 命令的来源（``scheduled_rig``）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, get_args

from server.composition import Composer
from server.contexts.steward.application.acting import BUTLER, ButlerActions, ToolCatalog
from server.contexts.steward.application.planner import ToolCall
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.application.turn_tools import TurnState
from server.contexts.steward.domain.attention import ConcernKind
from server.contexts.steward.domain.intent import Intent
from server.contexts.steward.extensions import (
    BUILTIN_TOOLS,
    TOOL_NAME,
    StewardExtension,
    StewardExtensions,
    TurnHandle,
)
from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.v2 import V2Config
from server.kernel.connectors.sources import Observation
from server.kernel.gate.ports import Origin
from server.kernel.gate.seal import SealKey
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import system_scope
from tests.fakes.steward_extension import DEMO_SEND, SenderExtension, demo_send_spec
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.turn_rig import A, answer, events, rig, say, turn, understand

if TYPE_CHECKING:
    from datetime import datetime

    from server.contexts.steward.domain.messages import Message
    from server.kernel.commands import CommandContext
    from tests.server.steward.turn_rig import Rig

SYSTEM = system_scope("own_a", "grants.schedule")
"""「到点办的事」的调用方：系统执行者。"""
BRIEF = "把上周小结拟好发给合伙人"
SOURCE = "grant:grt_1:2026-12-03"
MARKER = "外来标记-7f3a"
"""外来观测里的标记字串：扩展交回的结果里不该出现。"""
_KINDS = frozenset(get_args(ConcernKind))


@dataclass
class ScheduledRig:
    """接上第二版总线、待测扩展与发送扩展的管家线。"""

    r: Rig
    gate: TableGate
    sender: SenderExtension
    sends: list[CommandContext] = field(default_factory=list)

    async def open_commission(self) -> str:
        """为「到点办的事」开一件委托（像授权到点时那样按来源开）。"""
        item = await self.r.w.commission.open(A.as_actor(BUTLER), BRIEF,
                                              source_message_id=SOURCE)
        return item.id

    async def run(self, commission_id: str, *, source: str = SOURCE) -> None:
        """办一件到点的事。"""
        await self.r.runner.run_scheduled(SYSTEM, commission_id=commission_id, brief=BRIEF,
                                          source=source, labels=(OWNER_LABEL,))

    async def messages(self) -> list[Message]:
        """主人对话里的全部消息。"""
        return await self.r.docs.recent(A, limit=200)


def scheduled_rig(*extensions: StewardExtension) -> ScheduledRig:
    """第二版总线（``TableGate`` 第二版表、内存暂存、示例对外命令）上的管家线，接上给的扩展与
    ``SenderExtension``。"""
    holder: dict[str, Rig] = {}

    def now() -> datetime:
        """世界的时钟（世界在 ``rig()`` 里造好后才有）。"""
        return holder["r"].w.clock.now

    key = SealKey()
    gate = TableGate(FakeBudget(), table="v2", clock=now, seal_key=key)
    store = DocumentDeferredStore(lambda: holder["r"].w.storage, clock=now)
    bus = InMemoryCommandBus(gate, deferred=store, clock=now, seal_key=key, v2=True)
    sender = SenderExtension()
    exts = StewardExtensions([*extensions, sender])
    r = rig(bus=bus, v2=True, extensions=lambda: exts)
    holder["r"] = r
    s = ScheduledRig(r, gate, sender)
    bus.register(demo_send_spec(s.sends))
    return s


async def _turn_handle(r: Rig, intent: Intent | None = None) -> TurnHandle:
    """主人说了一句的一轮的把手（管家派命令走第二版）。"""
    msg = await say(r, "帮我处理一下")
    catalog = ToolCatalog(lambda: r.w.bus._commands, allow=())
    state = TurnState(scope=A, message=msg, progress=TurnProgress(r.docs, A, msg.id),
                      intent=intent)
    return TurnHandle(state, ButlerActions(lambda: r.w.bus, catalog, v2=True))


class StewardExtensionContract:
    """管家扩展的契约；子类给钩子。"""

    segment: ClassVar[str]
    expects_candidate: ClassVar[bool] = False

    def make_extension(self) -> StewardExtension:
        """造一个待测的扩展。"""
        raise NotImplementedError

    def register(self, composer: Composer) -> None:
        """这条线的组合模块登记扩展的那一步（段生效才登记）。"""
        raise NotImplementedError

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """一个合法的工具调用：（工具名，入参）。"""
        raise NotImplementedError

    async def _handle(self, turn: TurnHandle) -> str:
        """经登记表执行 ``sample_call``。"""
        exts = StewardExtensions([self.make_extension()])
        exts.tools(turn)
        name, args = self.sample_call()
        assert exts.owns(name, turn=turn), f"{name} 不是本轮给出的扩展工具"
        return await exts.handle(turn, ToolCall("c_contract", name, args, None))

    async def test_tool_names_valid_and_unique(self) -> None:
        """工具名都带「<扩展名>_」前缀、合形状、不撞内置名、互不重复。"""
        ext = self.make_extension()
        tools = StewardExtensions([ext]).tools(await _turn_handle(rig()))
        names = [t["name"] for t in tools]
        assert len(set(names)) == len(names)
        for name in names:
            assert name.startswith(f"{ext.name}_") and TOOL_NAME.fullmatch(name)
            assert name not in BUILTIN_TOOLS
        assert self.sample_call()[0] in names

    async def test_context_labels_trusted_only(self) -> None:
        """上下文块只带可信、非 secret 的标签（不合规则时登记表抛 ``ValueError``）。"""
        blocks = await StewardExtensions([self.make_extension()]).context(A, "最近怎么样")
        for block in blocks:
            assert all(lab.trust in ("owner", "verified") and lab.sensitivity != "secret"
                       for lab in block.labels)

    async def test_handle_returns_text_for_valid_args(self) -> None:
        """合法入参：交回给模型看的一段非空文字，不是参数错误。"""
        out = await self._handle(await _turn_handle(rig()))
        assert isinstance(out, str) and out.strip()
        assert "参数不合模式" not in out

    async def test_no_external_text_in_handle_result(self) -> None:
        """本轮外来账本里的原文不会出现在扩展交回的结果里（外来的只给句柄）。"""
        turn = await _turn_handle(rig())
        turn.add_external(Observation(
            source="mail", external_id="m_1", kind="message", summary=MARKER,
            ref="mail://m_1", fetched_at=_at(turn), label=EXTERNAL_LABEL))
        assert MARKER not in await self._handle(turn)

    async def test_off_when_segment_off(self) -> None:
        """段关着时组合不登记扩展；段开着恰好登记一个。"""
        off = Composer(V1Config(), v2=V2Config.model_validate(
            {"enabled": True, self.segment: {"enabled": False}}))
        self.register(off)
        assert off.extensions(StewardExtension) == ()  # type: ignore[type-abstract]
        on = Composer(V1Config(), v2=V2Config(enabled=True))
        self.register(on)
        assert len(on.extensions(StewardExtension)) == 1  # type: ignore[type-abstract]

    async def test_limit_outside_only_lowers(self) -> None:
        """扩展的工具只会把本轮的 ``needs_outside`` 降下来，不会升。"""
        for before in ("owner_asked", "none"):
            intent = Intent(literal="x", goal="x", confidence=1, is_commission=False,
                            needs_outside=before)  # type: ignore[arg-type]
            turn = await _turn_handle(rig(), intent)
            await self._handle(turn)
            assert turn.intent is not None
            assert turn.intent.needs_outside in (before, "none")

    async def test_add_candidate_goes_through_attention_budget(self) -> None:
        """一轮里扩展加的候选收口时过注意力预算：推出来的不超过上限、种类都认识。"""
        ext = self.make_extension()
        exts = StewardExtensions([ext])
        r = rig(extensions=lambda: exts)
        name, args = self.sample_call()
        await turn(r, "早", [model_reply(understand()), model_reply(tool_call(name, **args)),
                            answer("早。")])
        raised = await events(r, "steward.ConcernRaised")
        assert len(raised) <= r.section.max_surfaced
        assert all(e.payload["kind"] in _KINDS for e in raised)
        if self.expects_candidate:
            assert raised

    async def test_scheduled_turn_never_owner_said(self) -> None:
        """到点办的事派 OC 命令：来源是管家拟的、不带证据，对话里没有新的主人消息。"""
        s = scheduled_rig(self.make_extension())
        owners_before = [m for m in await s.messages() if m.role == "owner"]
        cid = await s.open_commission()
        s.r.w.model.script = [model_reply(tool_call("sender_send", to="合伙人", text="上周小结")),
                              answer("拟好了，等你看。")]
        await s.run(cid)
        sent = [q for q in s.gate.requests if q.action == DEMO_SEND]
        assert sent and all(q.origin == Origin.BUTLER_DRAFTED and q.evidence_ref is None
                            for q in sent)
        assert [m for m in await s.messages() if m.role == "owner"] == owners_before

    async def test_scheduled_turn_same_source_noop(self) -> None:
        """同一 ``source`` 办完再调：不再调模型、对话不多消息。"""
        s = scheduled_rig(self.make_extension())
        cid = await s.open_commission()
        s.r.w.model.script = [answer("办好了。")]
        await s.run(cid)
        calls, count = len(s.r.w.model.calls), len(await s.messages())
        await s.run(cid)
        assert len(s.r.w.model.calls) == calls
        assert len(await s.messages()) == count


def _at(turn: TurnHandle) -> datetime:
    """观测的读取时间：取本轮那条消息的时间。"""
    return turn._state.message.at


__all__ = ["BRIEF", "DEMO_SEND", "SOURCE", "SYSTEM", "ScheduledRig", "StewardExtensionContract",
           "scheduled_rig"]
