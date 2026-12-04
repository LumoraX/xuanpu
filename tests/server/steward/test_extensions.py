"""管家扩展点的协议与登记表（契约稿第 6.1 节）。"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel, ConfigDict

from server.contexts.steward.application.planner import ToolCall
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.application.turn_tools import TurnState
from server.contexts.steward.domain.attention import Candidate
from server.contexts.steward.domain.intent import Intent
from server.contexts.steward.domain.messages import DecisionCard
from server.contexts.steward.extensions import (
    ContextLines,
    PlannerTool,
    StewardExtensions,
    TurnHandle,
)
from server.kernel.commands import CommandResult
from server.kernel.errors import ConflictError
from server.kernel.gate.policy import R12_REASON
from server.kernel.models.ports import BudgetExceeded
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Label
from tests.fakes.scope import scope_for
from tests.server.steward.turn_rig import A, rig, say

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.scope import Scope

OWNER_SECRET = Label(OWNER_LABEL.compartment, "owner", "secret")


class NoteArgs(BaseModel):
    """``alpha_note`` 的入参。"""

    model_config = ConfigDict(extra="forbid")

    text: str


@dataclass
class Alpha:
    """测试扩展：一个 ``alpha_note`` 工具，``context`` 交回 ``block``，``handle`` 可设成抛错。"""

    name: str = "alpha"
    tool_names: tuple[str, ...] = ("alpha_note",)
    raise_on_handle: Exception | None = None
    block: ContextLines | None = None
    handle_calls: list[str] = field(default_factory=list)

    def rules(self) -> str:
        """规则一行。"""
        return f"- {self.name} 的规则"

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """按 ``tool_names`` 给工具。"""
        return [PlannerTool(n, "记一笔", NoteArgs) for n in self.tool_names]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """记下调用；按设定抛错。"""
        self.handle_calls.append(tool)
        if self.raise_on_handle is not None:
            raise self.raise_on_handle
        return "记好了"

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """交回设定的块。"""
        return self.block

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """看过了。"""
        return f"{self.name} 看过了"


@dataclass
class Beta(Alpha):
    """另一个测试扩展：没有工具，``context`` 可设成抛错。"""

    name: str = "beta"
    tool_names: tuple[str, ...] = ()
    raise_on_context: BaseException | None = None

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """按设定抛错，否则交回一块。"""
        if self.raise_on_context is not None:
            raise self.raise_on_context
        return ContextLines("贝塔", ("一行",), (OWNER_LABEL,))

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """不说什么。"""
        return None


@dataclass
class FakeActions:
    """记下派出的命令，交回设定的结果。"""

    result: CommandResult
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def run(self, scope: Scope, command: str, payload: Mapping[str, Any],
                  **kwargs: Any) -> CommandResult:
        """记一笔。"""
        self.calls.append({"command": command, "payload": dict(payload), **kwargs})
        return self.result


async def _state(intent: Intent | None = None) -> TurnState:
    """一轮的状态：主人说了一句。"""
    r = rig()
    msg = await say(r, "给老张发个信说晚到")
    return TurnState(scope=A, message=msg, progress=TurnProgress(r.docs, A, msg.id),
                     intent=intent)


def _handle(state: TurnState, actions: FakeActions | None = None) -> TurnHandle:
    """包一个把手。"""
    acts = actions or FakeActions(CommandResult(ok=True, data={}))
    return TurnHandle(state, acts)  # type: ignore[arg-type]


async def test_sorted_and_duplicate_name() -> None:
    """按名字排序；重名抛错。"""
    exts = StewardExtensions([Beta(), Alpha()])
    assert exts.rules() == "- alpha 的规则\n- beta 的规则"
    with pytest.raises(ValueError, match="重复"):
        StewardExtensions([Alpha(), Alpha()])


async def test_tool_name_rules() -> None:
    """缺前缀、大写、撞内置名、含 ``__``（命令目录的 ``<上下文>__<命令>`` 形状）都抛错。"""
    turn = _handle(await _state())
    for ext in (Alpha(tool_names=("note",)), Alpha(tool_names=("alpha_Note",)),
                Alpha(name="web", tool_names=("web_search",)),
                Alpha(name="agenda", tool_names=("agenda__create_todo",)),
                Alpha(tool_names=("alpha__x",))):
        with pytest.raises(ValueError):
            StewardExtensions([ext]).tools(turn)
    tools = StewardExtensions([Alpha()]).tools(turn)
    assert [t["name"] for t in tools] == ["alpha_note"]
    assert set(tools[0]) == {"name", "description", "input_schema"}


async def test_handle_validates_first() -> None:
    """入参不合：只说字段，不调扩展。"""
    alpha = Alpha()
    exts = StewardExtensions([alpha])
    turn = _handle(await _state())
    exts.tools(turn)
    assert exts.owns("alpha_note", turn=turn) and not exts.owns("reply", turn=turn)
    out = await exts.handle(turn, ToolCall("c0", "alpha_note", {}, None))
    assert "text" in out
    assert alpha.handle_calls == []


async def test_handle_platform_error() -> None:
    """平台错误化成一句；预算超限往外抛。"""
    alpha = Alpha(raise_on_handle=ConflictError("撞了"))
    exts = StewardExtensions([alpha])
    turn = _handle(await _state())
    exts.tools(turn)
    call = ToolCall("c0", "alpha_note", {"text": "x"}, None)
    assert await exts.handle(turn, call) == "alpha_note 没办成（conflict）。"
    alpha.raise_on_handle = BudgetExceeded("over_cap")  # type: ignore[arg-type]
    with pytest.raises(BudgetExceeded):
        await exts.handle(turn, call)


async def test_context_labels_trusted_only() -> None:
    """外来标签、secret、超行数、超字数、没带标签（出处）都抛错。"""
    bad = (ContextLines("t", ("a",), (EXTERNAL_LABEL,)),
           ContextLines("t", ("a",), (OWNER_SECRET,)),
           ContextLines("t", tuple("x" * 13), (OWNER_LABEL,)),
           ContextLines("t", ("x" * 201,), (OWNER_LABEL,)),
           ContextLines("t", ("a",), ()))
    for block in bad:
        with pytest.raises(ValueError):
            await StewardExtensions([Alpha(block=block)]).context(A, "x")


async def test_context_platform_error_degrades(caplog: pytest.LogCaptureFixture) -> None:
    """一个扩展的上下文超时：只少这一块，记一条只含扩展名的 WARNING。"""
    alpha = Alpha(block=ContextLines("阿尔法", ("一行",), (OWNER_LABEL,), ("asr_1",)))
    exts = StewardExtensions([alpha, Beta(raise_on_context=TimeoutError())])
    with caplog.at_level(logging.WARNING, logger="server.contexts.steward.extensions"):
        blocks = await exts.context(A, "主人的秘密原话")
    assert [b.title for b in blocks] == ["阿尔法"]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "beta" in warnings[0].getMessage()
    assert "主人的秘密原话" not in warnings[0].getMessage()


async def test_context_other_errors_raise() -> None:
    """平台错误与超时以外的异常照常往外抛（扩展写错了）。"""
    exts = StewardExtensions([Beta(raise_on_context=RuntimeError("bug"))])
    with pytest.raises(RuntimeError):
        await exts.context(A, "x")


async def test_remember_prefix() -> None:
    """记进度的键带扩展名前缀，别的扩展取不到。"""
    state = await _state()
    turn = _handle(state)
    await turn.for_extension("alpha").remember("k", "v")
    assert state.progress.get("alpha", "k") == "v"
    assert turn.for_extension("alpha").recall("k") == "v"
    assert turn.for_extension("beta").recall("k") is None
    with pytest.raises(ValueError):
        await turn.remember("k", "v")


async def test_limit_outside_only_lowers() -> None:
    """只降成 none，可重复调；没领会时不抛。"""
    intent = Intent(literal="x", goal="x", confidence=1, is_commission=False,
                    needs_outside="owner_asked")
    state = await _state(intent)
    turn = _handle(state)
    turn.limit_outside()
    assert state.intent is not None and state.intent.needs_outside == "none"
    turn.limit_outside()
    assert state.intent.needs_outside == "none"
    _handle(await _state()).limit_outside()


async def test_add_candidate_rules() -> None:
    """摘要为空、种类不认识抛错；合法的进本轮候选。"""
    state = await _state()
    turn = _handle(state)
    base = {"stable_id": "s", "ref": None, "evidence_ref": None, "urgency": 0.5}
    with pytest.raises(ValueError):
        turn.add_candidate(Candidate(kind="interest", summary="", **base))
    with pytest.raises(ValueError):
        turn.add_candidate(Candidate(kind="gossip", summary="x", **base))  # type: ignore[arg-type]
    good = Candidate(kind="interest", summary="老张换了工作", **base)
    turn.add_candidate(good)
    assert state.candidates == [good]


async def test_run_waiting_adds_decision_card() -> None:
    """停在门前：自动加一张带等到几点、到点办法与拟稿的等我卡；证据是本轮主人那条消息。"""
    state = await _state()
    actions = FakeActions(CommandResult(
        ok=False, data={"wait_until": "2026-12-04T09:00:00+00:00", "draft_ref": "drf_1"},
        decision_id="dec_1", reason=R12_REASON, waiting=True))
    turn = _handle(state, actions)
    await turn.run("outbound.send", {"to": "老张"}, labels=turn.labels(), on_silence="do")
    assert state.cards[-1] == DecisionCard(
        "dec_1", R12_REASON, wait_until=datetime(2026, 12, 4, 9, 0, tzinfo=UTC),
        on_silence="do", draft_ref="drf_1")
    call = actions.calls[0]
    assert call["evidence_ref"] == state.message.id
    assert call["owner_text"] == state.message.text
    assert call["idempotency_key"].startswith(f"{state.message.id}:outbound.send:")


async def test_run_scheduled_has_no_owner_words() -> None:
    """到点的一轮：不带主人原话与证据，``owner_text`` 为空。"""
    state = await _state()
    state.scheduled = True
    actions = FakeActions(CommandResult(ok=True, data={}))
    turn = _handle(state, actions)
    assert turn.scheduled and turn.owner_text == ""
    await turn.run("agenda.create_todo", {"title": "x"}, labels=turn.labels())
    assert actions.calls[0]["owner_text"] is None
    assert actions.calls[0]["evidence_ref"] is None
    assert state.cards == []


async def test_on_intent_texts() -> None:
    """领会之后的文字按名字顺序、跳过 None。"""
    exts = StewardExtensions([Beta(), Alpha()])
    intent = Intent.trivial("x")
    assert await exts.on_intent(_handle(await _state()), intent) == ["alpha 看过了"]


@dataclass
class PerOwner(Alpha):
    """按本轮主人给不同工具的扩展：own_a 只有 ``dyn_a``，别人只有 ``dyn_b``。"""

    name: str = "dyn"

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """工具表随本轮主人变。"""
        tool = "dyn_a" if turn.scope.owner_id == "own_a" else "dyn_b"
        return [PlannerTool(tool, "记一笔", NoteArgs)]


async def test_concurrent_turns_keep_own_tool_tables() -> None:
    """同一个登记表、两位主人的两轮交错：各自只认、只执行本轮给出的工具（红线 2）。"""
    shared = PerOwner()
    exts = StewardExtensions([shared])
    turn_a = _handle(await _state())
    r = rig()
    msg_b = await say(r, "别的主人的一句")
    b_scope = scope_for("own_b")
    turn_b = _handle(TurnState(scope=b_scope, message=msg_b,
                               progress=TurnProgress(r.docs, b_scope, msg_b.id)))
    exts.tools(turn_a)
    exts.tools(turn_b)          # 第二轮给工具在第一轮执行之前
    assert exts.owns("dyn_a", turn=turn_a) and not exts.owns("dyn_b", turn=turn_a)
    assert exts.owns("dyn_b", turn=turn_b) and not exts.owns("dyn_a", turn=turn_b)
    out = await exts.handle(turn_a, ToolCall("c0", "dyn_a", {"text": "x"}, None))
    assert out == "记好了" and shared.handle_calls == ["dyn_a"]
    # 本轮没给出的工具名（另一轮的）不执行
    assert "没有" in await exts.handle(turn_a, ToolCall("c1", "dyn_b", {"text": "x"}, None))
    assert shared.handle_calls == ["dyn_a"]
