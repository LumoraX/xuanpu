"""闸门判定表与撤回的契约测试：假实现 ``TableGate``、``FakeUndo`` 跑这一套。

L6 的真闸门做好后在这里再加一个 ``GateContract`` 子类。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from pydantic import BaseModel, Field

from server.kernel.commands import CommandResult, CommandSpec, InMemoryCommandBus
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, UndoExpired, UndoNotFound
from tests.contracts.gate_suite import A, B, GateContract, req
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock

if TYPE_CHECKING:
    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import UsageBudget
    from server.kernel.scope import Scope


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


class RestoreInput(BaseModel):
    """反向命令的入参：把标题改回去。"""

    title: str = Field(json_schema_extra={"label": {"zh": "标题", "en": "Title"}})


class _Notes:
    """被撤回命令改动的「数据」。"""

    def __init__(self) -> None:
        """初始标题。"""
        self.title = "新标题"

    async def restore(self, scope: Scope, payload: BaseModel) -> CommandResult:
        """反向命令：把标题改回去。"""
        assert isinstance(payload, RestoreInput)
        self.title = payload.title
        return CommandResult(ok=True, data={"title": payload.title})


@pytest.fixture
def clock() -> FakeClock:
    """固定起点的假时钟。"""
    return FakeClock(datetime(2026, 12, 1, 9, tzinfo=UTC))


@pytest.fixture
def notes() -> _Notes:
    """一份可被撤回改动的数据。"""
    return _Notes()


@pytest.fixture
def undo(clock: FakeClock, notes: _Notes) -> FakeUndo:
    """接在真命令总线（假闸门）上的撤回登记处。"""
    bus = InMemoryCommandBus(TableGate(FakeBudget()))
    bus.register(CommandSpec(
        name="notes.restore_title", input_model=RestoreInput, handler=notes.restore,
        form=form_from_model(RestoreInput, section="settings"),
        effect=EffectClass.OWNER_DOMAIN, title={"zh": "改回标题", "en": "Restore title"}))
    return FakeUndo(clock, bus)


async def test_undo_handle_expires_in_30_days_and_discard(undo: FakeUndo,
                                                          clock: FakeClock) -> None:
    """句柄 30 天后过期；丢弃后再撤回抛 ``UndoNotFound``。"""
    handle = await undo.register(A, command="notes.restore_title", inverse={"title": "旧标题"},
                                 summary="改了标题")
    assert handle.expires_at - clock.now == timedelta(days=30)
    assert await undo.discard(A, handle.undo_id) is True
    assert await undo.discard(A, handle.undo_id) is False
    with pytest.raises(UndoNotFound):
        await undo.undo(A, handle.undo_id)


async def test_undo_dispatches_inverse_once(undo: FakeUndo, notes: _Notes) -> None:
    """撤回经命令总线执行反向命令；成功后句柄用掉，不能再撤一次。"""
    handle = await undo.register(A, command="notes.restore_title", inverse={"title": "旧标题"},
                                 summary="改了标题")
    result = await undo.undo(A, handle.undo_id)
    assert result.ok
    assert notes.title == "旧标题"
    with pytest.raises(UndoNotFound):
        await undo.undo(A, handle.undo_id)


async def test_undo_after_expiry_raises(undo: FakeUndo, clock: FakeClock,
                                        notes: _Notes) -> None:
    """过了 30 天撤回抛 ``UndoExpired``，数据不动。"""
    handle = await undo.register(A, command="notes.restore_title", inverse={"title": "旧标题"},
                                 summary="改了标题")
    await clock.advance(timedelta(days=30).total_seconds())
    with pytest.raises(UndoExpired):
        await undo.undo(A, handle.undo_id)
    assert notes.title == "新标题"


async def test_undo_isolated_by_owner(undo: FakeUndo) -> None:
    """别的主人拿着撤回号也撤不了、丢不掉。"""
    handle = await undo.register(A, command="notes.restore_title", inverse={"title": "旧标题"},
                                 summary="改了标题")
    with pytest.raises(UndoNotFound):
        await undo.undo(B, handle.undo_id)
    assert await undo.discard(B, handle.undo_id) is False
