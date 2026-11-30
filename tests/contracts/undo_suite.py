"""``UndoRegistry`` 的契约（规范第 7.1 节）：假实现 ``FakeUndo`` 与 L6 的真实现都过同一套。

用法：继承 ``UndoContract``，实现 ``make_undo(clock, bus)``：用给定的假时钟（``clock.now`` 是当前
时间，算 30 天期限）与命令总线（执行反向命令；上面已登记 ``notes.restore_title``）造一个空的撤回
登记处。本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest
from pydantic import BaseModel, Field

from server.kernel.commands import CommandResult, CommandSpec, InMemoryCommandBus
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, UndoExpired, UndoNotFound
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.commands import CommandBus, CommandContext
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")


class RestoreInput(BaseModel):
    """反向命令的入参：把标题改回去。"""

    title: str = Field(json_schema_extra={"label": {"zh": "标题", "en": "Title"}})


class Notes:
    """被撤回命令改动的「数据」。"""

    def __init__(self) -> None:
        """初始标题。"""
        self.title = "新标题"
        self.fail = False

    async def restore(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """反向命令：把标题改回去；``fail`` 为真时办不成。"""
        assert isinstance(payload, RestoreInput)
        if self.fail:
            return CommandResult(ok=False, data={}, reason="暂时改不回去")
        self.title = payload.title
        return CommandResult(ok=True, data={"title": payload.title})


def restore_bus(notes: Notes) -> CommandBus:
    """接在假闸门上、登记了反向命令 ``notes.restore_title`` 的命令总线。"""
    bus = InMemoryCommandBus(TableGate(FakeBudget()))
    bus.register(CommandSpec(
        name="notes.restore_title", input_model=RestoreInput, handler=notes.restore,
        form=form_from_model(RestoreInput, section="settings"),
        effect=EffectClass.OWNER_DOMAIN, title={"zh": "改回标题", "en": "Restore title"},
        undoable=False))  # 撤回用的反向命令本身不再交回撤回句柄
    return bus


class UndoContract:
    """``UndoRegistry`` 的契约用例。"""

    def make_undo(self, clock: FakeClock, bus: CommandBus) -> UndoRegistry:
        """造一个空的撤回登记处。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个时钟、一份数据、一条总线、一个登记处。"""
        self.clock = FakeClock(datetime(2026, 12, 1, 9, tzinfo=UTC))
        self.notes = Notes()
        self.undo = self.make_undo(self.clock, restore_bus(self.notes))

    async def _register(self, scope: Scope = A) -> str:
        """登记一个「改了标题」的撤回，交回撤回号。"""
        handle = await self.undo.register(scope, command="notes.restore_title",
                                          inverse={"title": "旧标题"}, summary="改了标题")
        assert handle.expires_at - self.clock.now == timedelta(days=30)
        return handle.undo_id

    async def test_expires_in_30_days_and_discard(self) -> None:
        """句柄 30 天后过期；丢弃后再撤回抛 ``UndoNotFound``，再丢返回 False。"""
        undo_id = await self._register()
        assert await self.undo.discard(A, undo_id) is True
        assert await self.undo.discard(A, undo_id) is False
        with pytest.raises(UndoNotFound):
            await self.undo.undo(A, undo_id)

    async def test_dispatches_inverse_once(self) -> None:
        """撤回经命令总线执行反向命令；成功后句柄用掉，不能再撤一次。"""
        undo_id = await self._register()
        result = await self.undo.undo(A, undo_id)
        assert result.ok
        assert self.notes.title == "旧标题"
        with pytest.raises(UndoNotFound):
            await self.undo.undo(A, undo_id)

    async def test_failed_inverse_keeps_handle(self) -> None:
        """反向命令没办成：交回 ok=False，句柄留着，之后可再试。"""
        undo_id = await self._register()
        self.notes.fail = True
        assert not (await self.undo.undo(A, undo_id)).ok
        self.notes.fail = False
        assert (await self.undo.undo(A, undo_id)).ok

    async def test_after_expiry_raises(self) -> None:
        """过了 30 天撤回抛 ``UndoExpired``，数据不动。"""
        undo_id = await self._register()
        await self.clock.advance(timedelta(days=30).total_seconds())
        with pytest.raises(UndoExpired):
            await self.undo.undo(A, undo_id)
        assert self.notes.title == "新标题"

    async def test_isolated_by_owner(self) -> None:
        """别的主人拿着撤回号也撤不了、丢不掉。"""
        undo_id = await self._register()
        with pytest.raises(UndoNotFound):
            await self.undo.undo(B, undo_id)
        assert await self.undo.discard(B, undo_id) is False
        assert (await self.undo.undo(A, undo_id)).ok
