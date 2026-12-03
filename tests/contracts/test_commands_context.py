"""命令总线：处理函数拿到的来历（``CommandContext``）、撤回句柄的强制、留痕结果与效应的变更类别。

规范第 6 节：处理函数收 ``(scope, input, ctx)``；主人地盘里的新建、修改、删除成功后必须交回撤回
句柄（``undoable=False`` 豁免）；返回值不是 ``CommandResult`` 记 ``unknown``；对外、钱、审批、承诺
的处理函数抛错记 ``unknown``；只读的效应 ``change`` 只能是 ``none``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.commands import (
    CommandContext,
    CommandResult,
    InMemoryCommandBus,
    UndoMissing,
)
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.contracts.test_commands import UNDO, RecordingGate, _spec
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pydantic import BaseModel

    from server.kernel.scope import Scope

A = scope_for("own_a")
BUTLER = scope_for("own_a", Actor("butler", "butler"))


def _returning(result: Any, seen: list[CommandContext] | None = None) -> Any:
    """造一个交回 ``result`` 的处理函数，并把收到的来历记进 ``seen``。"""

    async def handle(scope: Scope, payload: BaseModel, ctx: CommandContext) -> Any:
        if seen is not None:
            seen.append(ctx)
        return result

    return handle


async def test_handler_receives_owner_context() -> None:
    """主人本人调用：处理函数拿到 OWNER_SAID、缺省的主人标签、判定号与幂等键。"""
    gate, seen = RecordingGate(), []
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], handler=_returning(CommandResult(True, {}, undo=UNDO), seen)))
    await bus.dispatch(A, "agenda.create_todo", {"title": "x"}, idempotency_key="k9")
    assert seen == [CommandContext(labels=(OWNER_LABEL,), origin=Origin.OWNER_SAID,
                                   decision_id="dec_1", idempotency_key="k9")]


async def test_handler_receives_butler_provenance() -> None:
    """管家调用：处理函数拿到如实传的来源与标签（与交给闸门的一样），据此给新记录打 trust。"""
    gate, seen = RecordingGate(), []
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], handler=_returning(CommandResult(True, {}, undo=UNDO), seen)))
    await bus.dispatch(BUTLER, "agenda.create_todo", {"title": "x"},
                       labels=[EXTERNAL_LABEL], origin=Origin.EXTERNAL_DERIVED)
    (ctx,) = seen
    assert ctx.labels == (EXTERNAL_LABEL,) == gate.requests[0].input_labels
    assert ctx.origin is Origin.EXTERNAL_DERIVED
    assert ctx.idempotency_key is None


@pytest.mark.parametrize("change", ["create", "modify", "delete"])
async def test_owner_domain_change_without_undo_is_rejected(change: str) -> None:
    """主人地盘里的改动成功了却没交回撤回句柄：留痕记 failed，抛 UndoMissing。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], change=change, handler=_returning(CommandResult(True, {}))))
    with pytest.raises(UndoMissing, match="撤回"):
        await bus.dispatch(A, "agenda.create_todo", {"title": "x"})
    assert gate.records == [("dec_1", "failed")]


async def test_undoable_false_exempts() -> None:
    """有意不可撤回的命令（undoable=False）成功时不带句柄也照常记 done。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], change="delete", undoable=False,
                       handler=_returning(CommandResult(True, {}))))
    result = await bus.dispatch(A, "agenda.create_todo", {"title": "x"})
    assert result.ok and gate.records == [("dec_1", "done")]


@pytest.mark.parametrize(("effect", "change"), [
    (EffectClass.OWNER_DOMAIN, "none"),
    (EffectClass.OUTWARD, "create"),
])
async def test_undo_not_required_outside_owner_domain_changes(effect: EffectClass,
                                                              change: str) -> None:
    """不是主人地盘里的改动（change=none 或别的效应）：不要求撤回句柄。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], effect=effect, change=change, target="self" if
                       effect is EffectClass.OUTWARD else None,
                       handler=_returning(CommandResult(True, {}))))
    assert (await bus.dispatch(A, "agenda.create_todo", {"title": "x"})).ok
    assert gate.records == [("dec_1", "done")]


async def test_failed_result_needs_no_undo() -> None:
    """处理函数交回 ok=False：没改动，不要求句柄，留痕记 failed。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], handler=_returning(CommandResult(False, {}, reason="办不成"))))
    result = await bus.dispatch(A, "agenda.create_todo", {"title": "x"})
    assert not result.ok and gate.records == [("dec_1", "failed")]


@pytest.mark.parametrize("returned", [None, {"ok": True}, "done"])
async def test_non_result_return_is_unknown_and_type_error(returned: Any) -> None:
    """处理函数交回的不是 CommandResult：做到哪步不清楚，记 unknown 并抛 TypeError。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], handler=_returning(returned)))
    with pytest.raises(TypeError, match="CommandResult"):
        await bus.dispatch(A, "agenda.create_todo", {"title": "x"})
    assert gate.records == [("dec_1", "unknown")]


@pytest.mark.parametrize(("effect", "outcome"), [
    (EffectClass.OUTWARD, "unknown"),
    (EffectClass.MONEY, "unknown"),
    (EffectClass.APPROVAL, "unknown"),
    (EffectClass.COMMITMENT, "unknown"),
    (EffectClass.OWNER_DOMAIN, "failed"),
])
async def test_handler_exception_outcome_by_effect(effect: EffectClass, outcome: str) -> None:
    """抛错时：对外、钱、审批、承诺可能已经发出去了，记 unknown；主人地盘里的记 failed。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)

    async def boom(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        raise RuntimeError("半路坏了")

    bus.register(_spec([], effect=effect, handler=boom))
    with pytest.raises(RuntimeError):
        await bus.dispatch(A, "agenda.create_todo", {"title": "x"})
    assert gate.records == [("dec_1", outcome)]


@pytest.mark.parametrize("effect", [EffectClass.READ_EXTERNAL, EffectClass.MODEL_CALL,
                                    EffectClass.SEARCH])
@pytest.mark.parametrize("change", ["create", "modify", "delete"])
def test_read_only_effects_must_declare_no_change(effect: EffectClass, change: str) -> None:
    """读外部、调模型、搜索只读不改：change 不是 none 就登记失败，并说清要写 none。"""
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(ValueError, match="'none'"):
        bus.register(_spec([], effect=effect, change=change, purpose=UsagePurpose.OWNER_TASK))
    bus.register(_spec([], effect=effect, change="none", purpose=UsagePurpose.OWNER_TASK))


def test_undoable_must_be_bool() -> None:
    """undoable 只收布尔值。"""
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(ValueError, match="undoable"):
        bus.register(_spec([], undoable="no"))
