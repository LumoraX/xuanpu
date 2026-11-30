"""真撤回登记处 ``GovernedUndo`` 的服务测试：30 天期限、并发只撤一次、结果不明停下、留痕。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import anyio
import pytest
from pydantic import BaseModel, Field

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import RECORDS, UNDOS
from server.contexts.governance.application.undo_service import UNDO_WINDOW, GovernedUndo
from server.kernel.commands import CommandResult, CommandSpec, InMemoryCommandBus
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, UndoExpired, UndoHandle, UndoNotFound
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.commands import CommandContext
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
COMMAND = "notes.restore_versioned"


class VersionedInput(BaseModel):
    """反向命令的入参：把标题改回去，带改动时的版本号。"""

    title: str = Field(json_schema_extra={"label": {"zh": "标题", "en": "Title"}})
    version: int = Field(json_schema_extra={"label": {"zh": "版本", "en": "Version"}})


class VNotes:
    """带版本号的「笔记」：反向命令只在版本没变时才改回去。"""

    def __init__(self) -> None:
        """登记后的样子：标题已改成新的，版本 2。"""
        self.title = "新标题"
        self.version = 2
        self.calls = 0
        self.delay = 0.0
        self.entered: anyio.Event | None = None
        self.release: anyio.Event | None = None
        self.handle: UndoHandle | None = None
        self.boom = False

    async def restore(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """反向命令：计数；可卡住、可慢、可抛错；版本对不上就不动。"""
        assert isinstance(payload, VersionedInput)
        self.calls += 1
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            await self.release.wait()
        if self.delay:
            await anyio.sleep(self.delay)
        if self.boom:
            raise RuntimeError("反向命令炸了")
        if payload.version != self.version:
            return CommandResult(ok=False, data={"title": self.title},
                                 reason="标题在那之后又改过，没动")
        self.title, self.version = payload.title, self.version + 1
        return CommandResult(ok=True, data={"title": self.title}, undo=self.handle)


class Env:
    """一条用例的环境：时钟、存储、闸门、总线、笔记。"""

    def __init__(self) -> None:
        """造齐全部假件。"""
        self.clock = FakeClock(datetime(2026, 12, 1, 9, tzinfo=UTC))
        self.storage = MemoryStorage(clock=lambda: self.clock.now)
        self.gate = TableGate(FakeBudget())
        self.bus = InMemoryCommandBus(self.gate)
        self.notes = VNotes()
        self.bus.register(CommandSpec(
            name=COMMAND, input_model=VersionedInput, handler=self.notes.restore,
            form=form_from_model(VersionedInput, section="settings"),
            effect=EffectClass.OWNER_DOMAIN, title={"zh": "改回标题", "en": "Restore title"},
            undoable=False))

    def undo(self, timeout: float = 30.0) -> GovernedUndo:
        """在同一份存储上造一个撤回登记处（多造几个等于多个进程）。"""
        return GovernedUndo(storage=lambda: self.storage, bus=lambda: self.bus,
                            clock=lambda: self.clock.now, timeout_seconds=timeout)

    async def register(self, undo: GovernedUndo, scope: Scope = A) -> str:
        """登记「改了标题」的撤回（期望版本 2），交回撤回号。"""
        handle = await undo.register(scope, command=COMMAND,
                                     inverse={"title": "旧标题", "version": 2},
                                     summary="改了标题")
        return handle.undo_id

    async def doc(self, undo_id: str) -> dict[str, Any]:
        """读撤回文档的 body。"""
        found = await self.storage.documents.get(A, UNDOS, undo_id)
        assert found is not None
        return found.body


@pytest.fixture
def env() -> Env:
    """每条用例一套新环境。"""
    return Env()


async def test_register_returns_und_id_and_30d(env: Env) -> None:
    """撤回号以 und_ 开头，30 天后过期；摘要超长不收。"""
    undo = env.undo()
    handle = await undo.register(A, command=COMMAND, inverse={"title": "旧标题", "version": 2},
                                 summary="改了标题")
    assert handle.undo_id.startswith("und_")
    assert handle.expires_at - env.clock.now == UNDO_WINDOW == timedelta(days=30)
    with pytest.raises(ValueError, match="200"):
        await undo.register(A, command=COMMAND, inverse={}, summary="字" * 201)


async def test_undo_at_29d23h_restores(env: Env) -> None:
    """验收 6：29 天 23 小时后还能撤，数据回到原样。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    await env.clock.advance(timedelta(days=29, hours=23).total_seconds())
    result = await undo.undo(A, undo_id)
    assert result.ok
    assert env.notes.title == "旧标题"


async def test_undo_after_30d_plus_1s_expired(env: Env) -> None:
    """30 天又 1 秒：抛 UndoExpired，消息说超过 30 天，数据不动。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    await env.clock.advance(timedelta(days=30, seconds=1).total_seconds())
    with pytest.raises(UndoExpired, match="超过 30 天"):
        await undo.undo(A, undo_id)
    assert env.notes.title == "新标题"
    assert env.notes.calls == 0


async def test_concurrent_undo_runs_inverse_once(env: Env) -> None:
    """验收 7：同一个撤回号并发撤两次，反向命令只跑一次，两边拿到同一个结果。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    env.notes.delay = 0.01
    results: list[CommandResult] = []

    async def one() -> None:
        results.append(await undo.undo(A, undo_id))

    async with anyio.create_task_group() as tg:
        tg.start_soon(one)
        tg.start_soon(one)
    assert env.notes.calls == 1
    assert len(results) == 2 and results[0] is results[1] and results[0].ok


async def test_other_process_sees_running(env: Env) -> None:
    """两个登记处共用存储：一个正在撤时另一个撤回交回「正在撤回」，不再派发。"""
    first, second = env.undo(), env.undo()
    undo_id = await env.register(first)
    env.notes.entered, env.notes.release = anyio.Event(), anyio.Event()
    results: list[CommandResult] = []

    async def run_first() -> None:
        results.append(await first.undo(A, undo_id))

    async with anyio.create_task_group() as tg:
        tg.start_soon(run_first)
        await env.notes.entered.wait()
        busy = await second.undo(A, undo_id)
        env.notes.release.set()
    assert not busy.ok and busy.reason == "正在撤回"
    assert busy.data == {"undo_id": undo_id}
    assert env.notes.calls == 1
    assert results[0].ok


async def test_target_changed_keeps_data(env: Env) -> None:
    """验收 8：登记后数据又改过，反向命令不动它；句柄仍 available，可再试。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    env.notes.title, env.notes.version = "又改过的标题", 3
    result = await undo.undo(A, undo_id)
    assert not result.ok and result.reason == "标题在那之后又改过，没动"
    assert env.notes.title == "又改过的标题"
    body = await env.doc(undo_id)
    assert body["status"] == "available"
    assert body["inverse"] == {"title": "旧标题", "version": 2}


async def test_timeout_goes_unknown(env: Env) -> None:
    """派发超时：交回「结果不明」，句柄停在 unknown，再撤不再派发。"""
    undo = env.undo(timeout=0.05)
    undo_id = await env.register(undo)
    env.notes.delay = 10
    result = await undo.undo(A, undo_id)
    assert not result.ok and result.reason is not None and "结果不明" in result.reason
    assert result.reason == "撤回结果不明；为免重复不会再撤，请到原处核对"
    assert (await env.doc(undo_id))["status"] == "unknown"
    assert [d.outcome for d in env.gate.decisions.values()] == ["unknown"]
    again = await undo.undo(A, undo_id)
    assert not again.ok and again.reason == "上次撤回结果不明；为免重复不会再撤，请到原处核对"
    assert env.notes.calls == 1


async def test_inverse_handle_discarded(env: Env) -> None:
    """反向命令自己交回的撤回句柄立即丢弃（第一版不做重做）。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    env.notes.handle = await undo.register(A, command=COMMAND,
                                           inverse={"title": "新标题", "version": 3},
                                           summary="撤回了改标题")
    assert (await undo.undo(A, undo_id)).ok
    assert await undo.discard(A, env.notes.handle.undo_id) is False
    with pytest.raises(UndoNotFound):
        await undo.undo(A, env.notes.handle.undo_id)
    body = await env.doc(env.notes.handle.undo_id)
    assert body["status"] == "discarded" and body["inverse"] == {}


async def test_events_and_records(env: Env) -> None:
    """登记与撤回各发一条事件、加一行留痕；done 之后快照清空。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    registered = await env.storage.read(A, types={"governance.UndoRegistered"})
    assert [e.payload["undo_id"] for e in registered] == [undo_id]
    assert registered[0].payload["command"] == COMMAND
    assert registered[0].payload["summary"] == "改了标题"
    rows = (await env.storage.documents.query(A, RECORDS)).items
    assert len(rows) == 1
    assert rows[0].id.startswith("rec_")
    assert (rows[0].body["kind"], rows[0].body["undo_id"], rows[0].body["ref"],
            rows[0].body["action"]) == ("undo_registered", undo_id, undo_id, COMMAND)

    assert (await undo.undo(A, undo_id)).ok
    performed = await env.storage.read(A, types={"governance.UndoPerformed"})
    assert [(e.payload["undo_id"], e.payload["ok"]) for e in performed] == [(undo_id, True)]
    rows = (await env.storage.documents.query(A, RECORDS, where={"kind": "undo_performed"})).items
    assert len(rows) == 1
    row = rows[0].body
    assert (row["action"], row["outcome"], row["ref"], row["undo_id"], row["summary"]) == (
        "governance.undo", "done", undo_id, None, "改了标题")
    body = await env.doc(undo_id)
    assert body["status"] == "done" and body["inverse"] == {}
    assert body["result"] == {"ok": True, "reason": None}


async def test_discard_removes_snapshot(env: Env) -> None:
    """丢弃：状态 discarded、快照清空；别的主人丢不掉。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    assert await undo.discard(B, undo_id) is False
    assert await undo.discard(A, undo_id) is True
    body = await env.doc(undo_id)
    assert body["status"] == "discarded" and body["inverse"] == {}


async def test_handler_error_returns_to_available(env: Env) -> None:
    """反向命令抛错：句柄回到 available 后原样抛出，之后可再试；留痕记 failed。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    env.notes.boom = True
    with pytest.raises(RuntimeError, match="炸了"):
        await undo.undo(A, undo_id)
    assert (await env.doc(undo_id))["status"] == "available"
    rows = (await env.storage.documents.query(A, RECORDS, where={"kind": "undo_performed"})).items
    assert [r.body["outcome"] for r in rows] == ["failed"]
    env.notes.boom = False
    assert (await undo.undo(A, undo_id)).ok


async def test_cancelled_caller_goes_unknown(env: Env) -> None:
    """撤回的人被取消：做到哪一步不清楚，句柄停在 unknown，不会卡在 running。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    env.notes.entered, env.notes.release = anyio.Event(), anyio.Event()
    async with anyio.create_task_group() as tg:
        tg.start_soon(undo.undo, A, undo_id)
        await env.notes.entered.wait()
        tg.cancel_scope.cancel()
    assert (await env.doc(undo_id))["status"] == "unknown"
    again = await undo.undo(A, undo_id)
    assert again.reason == "上次撤回结果不明；为免重复不会再撤，请到原处核对"


async def test_available_lists_live_handles_newest_first(env: Env) -> None:
    """available 只列还能撤的（未过期、未用掉），新的在前。"""
    undo = env.undo()
    old = await env.register(undo)
    await env.clock.advance(60)
    new = await env.register(undo)
    used = await env.register(undo)
    assert await undo.discard(A, used) is True
    assert [e.id for e in await undo.available(A)] == [new, old]
    assert await undo.available(B) == []
    await env.clock.advance(timedelta(days=30).total_seconds() - 30)
    assert [e.id for e in await undo.available(A)] == [new]


async def test_success_result_drops_inverse_handle(env: Env) -> None:
    """成功的撤回交回的结果不带反向命令自己的（已丢弃的）句柄。"""
    undo = env.undo()
    undo_id = await env.register(undo)
    env.notes.handle = await undo.register(A, command=COMMAND,
                                           inverse={"title": "新标题", "version": 3},
                                           summary="撤回了改标题")
    result = await undo.undo(A, undo_id)
    assert result.ok and result.undo is None
