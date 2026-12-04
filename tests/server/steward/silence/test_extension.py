"""管家扩展 ``silence``（设计稿第 5.9 节）：规则、上下文行、``silence_hold``；过管家扩展点契约。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar

from server.composition.silence import add_extension
from server.contexts.steward.silence.extension import RULES, TOOL, HoldArgs, SilenceExtension
from server.kernel.commands import CommandResult
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.fakes.owner import FakeOwnerProfiles
from tests.server.silence.fixtures import BUTLER, NOW, sh

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.composition import Composer
    from server.contexts.steward.extensions import StewardExtension
    from server.kernel.scope import Label, Scope

WATCH = {"decision_id": "dec_1", "summary": "给老周回邮件", "on_silence": "do",
         "wait_until": sh(9, 15).isoformat(), "state": "waiting"}


def make(watches: list[dict[str, Any]] | None = None) -> SilenceExtension:
    """查询交回固定盯守的扩展。"""
    rows = [WATCH] if watches is None else watches

    async def query(scope: Scope, name: str, params: Mapping[str, Any]) -> Mapping[str, Any]:
        """只认 ``silence.watches``。"""
        assert (name, dict(params)) == ("silence.watches", {"state": "waiting"})
        return {"watches": rows}

    profiles = FakeOwnerProfiles()
    return SilenceExtension(query=query, profiles=lambda: profiles, clock=lambda: NOW)


@dataclass
class FakeTurn:
    """``TurnHandle`` 的假件：记下派的命令。"""

    scheduled: bool = False
    tainted: bool = False
    scope: Any = BUTLER
    result: CommandResult = field(default_factory=lambda: CommandResult(
        ok=True, data={"decision_id": "dec_1", "state": "held", "summary": "给老周回邮件"}))
    runs: list[tuple[str, dict[str, Any], tuple[Label, ...]]] = field(default_factory=list)

    def labels(self, *extra: Label) -> tuple[Label, ...]:
        """染了外来就带外来标签。"""
        return (OWNER_LABEL, EXTERNAL_LABEL) if self.tainted else (OWNER_LABEL,)

    async def run(self, command: str, payload: Mapping[str, Any], *,
                  labels: tuple[Label, ...], on_silence: Any = None) -> CommandResult:
        """记下、交回预设结果。"""
        self.runs.append((command, dict(payload), labels))
        return self.result


async def test_rules_mention_choices_and_tool() -> None:
    """规则说清 do、skip 怎么选、拿不准用 skip、先别发调工具。"""
    assert "do" in RULES and "skip" in RULES and "拿不准用 skip" in RULES and TOOL in RULES


async def test_context_lines() -> None:
    """在等的事一行一件，带时刻、打算与判定号；标签是主人的。"""
    block = await make().context(BUTLER, "最近怎么样")
    assert block is not None
    assert block.lines == ("给老周回邮件——到 12月9日 15:00 没回就发（dec_1）",)
    assert block.labels == (OWNER_LABEL,)
    assert await make([]).context(BUTLER, "x") is None
    many = await make([WATCH] * 20).context(BUTLER, "x")
    assert many is not None and len(many.lines) == 12


async def test_hold_dispatches_command_even_tainted() -> None:
    """``silence_hold`` 经 ``TurnHandle.run`` 派 ``silence.hold``；染过外来的一轮也给、也派。"""
    ext = make()
    turn = FakeTurn(tainted=True)
    assert [t.name for t in ext.planner_tools(turn)] == [TOOL]  # type: ignore[arg-type]
    out = await ext.handle(turn, TOOL, HoldArgs(decision_id="dec_1",  # type: ignore[arg-type]
                                                reason="主人说先别发"))
    assert out == "好，给老周回邮件到点不会自己办，一直等主人定。"
    [(command, payload, labels)] = turn.runs
    assert command == "silence.hold" and payload == {"decision_id": "dec_1",
                                                     "reason": "主人说先别发"}
    assert EXTERNAL_LABEL in labels


async def test_hold_refused_and_scheduled() -> None:
    """拦不下交回一句原因；到点的一轮不给工具。"""
    ext = make()
    turn = FakeTurn(result=CommandResult(ok=False, data={}, reason="被拒"))
    out = await ext.handle(turn, TOOL, HoldArgs(decision_id="d", reason="r"))  # type: ignore[arg-type]
    assert out == "没拦下：被拒。"
    assert ext.planner_tools(FakeTurn(scheduled=True)) == []  # type: ignore[arg-type]


class TestSilenceExtensionContract(StewardExtensionContract):
    """真扩展过管家扩展点契约。"""

    segment: ClassVar[str] = "silence"

    def make_extension(self) -> StewardExtension:
        """查询交回一件在等的事。"""
        return make()

    def register(self, composer: Composer) -> None:
        """组合模块登记扩展的那一步。"""
        add_extension(composer)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """拦下一件。"""
        return TOOL, {"decision_id": "dec_1", "reason": "主人说先别发"}


async def test_hold_without_id_takes_latest() -> None:
    """没填判定号：拦最近建的一件；没有在等的事就说不用拦。"""
    later = {**WATCH, "decision_id": "dec_2", "summary": "给老李发消息"}
    turn = FakeTurn()
    await make([WATCH, later]).handle(turn, TOOL, HoldArgs(reason="先别发"))  # type: ignore[arg-type]
    assert turn.runs[0][1]["decision_id"] == "dec_2"
    empty = FakeTurn()
    out = await make([]).handle(empty, TOOL, HoldArgs(reason="先别发"))  # type: ignore[arg-type]
    assert out == "现在没有到点会自己办的事，不用拦。" and empty.runs == []
