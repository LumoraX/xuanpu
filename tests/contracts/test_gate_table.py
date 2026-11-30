"""闸门判定表与撤回的契约测试：假实现 ``TableGate``、``FakeUndo`` 跑这一套。

L6 的真闸门与真撤回做好后，在自己的测试里各继承 ``GateContract``、``UndoContract``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.gate.ports import EffectClass
from tests.contracts.gate_suite import A, GateContract, req
from tests.contracts.undo_suite import UndoContract
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget

if TYPE_CHECKING:
    from server.kernel.commands import CommandBus
    from server.kernel.gate.ports import Gate, UndoRegistry
    from server.kernel.models.ports import UsageBudget
    from tests.fakes.scheduler import FakeClock


class TestTableGate(GateContract):
    """假闸门 ``TableGate`` 过判定表契约。"""

    def make_gate(self, budget: UsageBudget) -> Gate:
        """按预算造假闸门。"""
        return TableGate(budget)


async def test_table_gate_rejects_record_of_denied_decision() -> None:
    """没放行的判定不能记结果：那是调用方的错。"""
    gate = TableGate(FakeBudget())
    denied = await gate.decide(req(EffectClass.MONEY))
    with pytest.raises(ValueError, match="没放行"):
        await gate.record(A, denied.decision_id, outcome="done", receipt_ref=None)


class TestFakeUndo(UndoContract):
    """假撤回登记处 ``FakeUndo`` 过撤回契约。"""

    def make_undo(self, clock: FakeClock, bus: CommandBus) -> UndoRegistry:
        """接在给定总线上的假撤回。"""
        return FakeUndo(clock, bus)
