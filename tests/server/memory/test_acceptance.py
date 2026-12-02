"""记忆的端到端验收：真闸门、真撤回（``GovernedUndo``）、真记忆、真「忘掉了」留痕接在一起。

照 ``compose_all`` 的步骤组合：先调 ``server.composition.gate`` 与 ``server.composition.memory``，
再像补齐模块那样把还缺的端口补上假实现（存储是 ``MemoryStorage``，事件总线是
``InMemoryEventBus``）——**唯独不补命令总线**：补齐模块会交出一条接在表判闸门上的假总线，这里要
组合根收尾时用治理交出的真闸门（``GovernedGate``）造总线，判定、留痕都是真的。

时钟：两个组合模块都把模块级的 ``_now`` 交给闸门、撤回登记处与记忆服务；测试在组合之前把它
换成可调时钟（``monkeypatch``），于是「第 29 天撤回」走的是真撤回登记处的期限判断，不必手搭。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Any, cast

import pytest

import server.composition.gate as gate_module
import server.composition.memory as memory_module
from server.composition import Composer, import_event_modules
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.application.undo_service import GovernedUndo
from server.contexts.memory.adapters.index import NAMESPACES, NS_ASSERTION
from server.contexts.memory.api import MemoryApi
from server.contexts.memory.application.service import MemoryService
from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.events.ports import EventHandlerRegistry
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.storage.ports import Storage
from tests.fakes.composition import fake_ports
from tests.fakes.scope import scope_for
from tests.server.test_v1_wiring import config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.commands import CommandResult
    from server.kernel.events.memory import InMemoryEventBus
    from server.kernel.scope import Scope
    from server.kernel.storage.memory import MemoryStorage

A = scope_for("own_a")
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
SECRET = "E12345678"
FIXED = "E87654321"
PREDICATE = "note.passport"


class Clock:
    """可调时钟：每读一次往后走一微秒，同一时刻的两次修订也分得出先后。"""

    def __init__(self) -> None:
        """从 ``T0`` 起。"""
        self.now = T0
        self._ticks = count(1)

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now + timedelta(microseconds=next(self._ticks))

    def advance(self, delta: timedelta) -> None:
        """往后拨。"""
        self.now += delta


class World:
    """组合好的一套：命令总线、事件总线、存储、撤回登记处与时钟。"""

    def __init__(self, composer: Composer, clock: Clock) -> None:
        """从组合根取出要用的端口。"""
        self.composer = composer
        self.clock = clock
        self.bus = cast("CommandBus", composer.port(CommandBus))
        self.events = cast("InMemoryEventBus", composer.port(EventHandlerRegistry))
        self.st = cast("MemoryStorage", composer.port(Storage))

    async def run(self, name: str, payload: dict[str, Any],
                  scope: Scope = A) -> CommandResult:
        """派发一条命令并断言办成了，再等事件处理器跑完。"""
        result = await self.bus.dispatch(scope, name, payload)
        assert result.ok, result.reason
        await self.events.idle()
        return result

    async def undo(self, result: CommandResult) -> CommandResult:
        """经 ``governance.undo`` 撤回一次命令。"""
        assert result.undo is not None
        return await self.run("governance.undo", {"undo_id": result.undo.undo_id})

    async def query(self, name: str, params: dict[str, Any]) -> Any:
        """执行一条查询。"""
        return await self.bus.query(A, name, params)

    async def values(self, subject: str) -> list[str]:
        """这个主语在用的断言值。"""
        rows = (await self.query("memory.find", {"subject": subject}))["assertions"]
        return sorted(r["value"] for r in rows)

    async def dump(self) -> str:
        """本主人存储里的全部文档体（逐集合翻完）与全部事件载荷，转成一段 JSON 文本。"""
        docs: list[Any] = []
        for collection in await self.st.collections(A):
            after: str | None = None
            while True:
                page = await self.st.documents.query(A, collection, limit=100, after=after)
                docs.extend([collection, d.id, d.body] for d in page.items)
                if page.next_after is None:
                    break
                after = page.next_after
        events: list[Any] = []
        seq = 0
        while batch := await self.st.read(A, after_seq=seq, limit=500):
            events.extend([e.type, e.payload] for e in batch)
            seq = batch[-1].seq
        return json.dumps({"docs": docs, "events": events}, ensure_ascii=False, default=str)


def _compose() -> Composer:
    """照 ``compose_all`` 组合治理与记忆；缺的端口补假实现，命令总线除外（收尾时接真闸门造）。"""
    cfg = config()
    composer = Composer(cfg.v1, server=cfg)
    import_event_modules()
    gate_module.compose(composer)
    memory_module.compose(composer)
    taken = set(composer.ports()) | composer.promised_ports() | {CommandBus}
    for port_type, impl in fake_ports().items():
        if port_type not in taken:
            composer.provide(port_type, impl)
    composer.finish()
    return composer


@pytest.fixture
async def world(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    """换上可调时钟后组合真闸门、真撤回、真记忆，在 ``run()`` 里交出。"""
    clock = Clock()
    monkeypatch.setattr(gate_module, "_now", clock)
    monkeypatch.setattr(memory_module, "_now", clock)
    composer = _compose()
    assert isinstance(composer.port(MemoryApi), MemoryService)
    assert isinstance(composer.port(UndoRegistry), GovernedUndo)
    gate = composer.port(Gate)
    assert isinstance(gate, GovernedGate)
    assert isinstance(composer.port(CommandBus), InMemoryCommandBus)  # 收尾时用真闸门造的
    async with composer.run():
        yield World(composer, clock)


async def _person(w: World, name: str, aliases: str = "") -> str:
    """建一个人，交回实体 id。"""
    result = await w.run("memory.create_entity", {"kind": "person", "name": name,
                                                  "aliases": aliases})
    return cast("str", result.data["id"])


async def _say(w: World, subject: str, predicate: str, value: str) -> CommandResult:
    """主人在表单里记一条。"""
    return await w.run("memory.record", {"subject": subject, "predicate": predicate,
                                         "value": value})


async def test_forget_leaves_no_trace_but_one_record(world: World) -> None:
    """验收 7：记、改、忘之后，文档、修订、检索、撤回快照、事件日志、留痕里都找不到值与谓词；
    留痕里「删过一条记忆」恰好一条。"""
    w = world
    pid = await _person(w, "王小明")
    asr = await _say(w, pid, PREDICATE, f"护照号 {SECRET}")
    fixed = await w.run("memory.correct", {"assertion_id": asr.data["id"],
                                           "new_value": f"护照号 {FIXED}"})
    handles = {r.undo.undo_id for r in (asr, fixed) if r.undo is not None}
    assert len(handles) == 2
    before = await w.dump()
    assert SECRET in before and FIXED in before  # 忘之前确实在（确认 dump 查得到）
    # dump 覆盖了治理的撤回句柄与留痕（放行的判定只进留痕），不只是记忆自己的集合
    assert {"governance.undo", "governance.record"} <= set(
        await w.st.collections(A))

    await w.run("memory.forget", {"assertion_id": asr.data["id"]})

    after = await w.dump()
    for needle in (SECRET, FIXED, PREDICATE, "护照"):
        assert needle not in after, needle
    for namespace in NAMESPACES:
        for q in (SECRET, FIXED, "护照号"):
            assert await w.st.index.search(A, namespace, q) == [], (namespace, q)
    assert not any(ns == NS_ASSERTION for ns, _ in await w.st.index_entries(A))
    undoables = (await w.query("governance.undoables", {}))["undoables"]
    assert not handles & {u["undo_id"] for u in undoables}
    records = (await w.query("governance.records", {"limit": 200}))["records"]
    assert [r["summary"] for r in records].count("删过一条记忆") == 1
    assert await w.values(pid) == []


async def test_correct_then_undo_real_registry(world: World) -> None:
    """验收 4（真撤回）：改正后只见新值；第 29 天经 ``governance.undo`` 撤回，旧值回来。"""
    w = world
    pid = await _person(w, "李四")
    asr = await _say(w, pid, "title", "总监")
    fixed = await w.run("memory.correct", {"assertion_id": asr.data["id"],
                                           "new_value": "副总裁"})
    assert fixed.data["id"] == asr.data["id"]
    assert await w.values(pid) == ["副总裁"]
    w.clock.advance(timedelta(days=29))
    back = await w.undo(fixed)
    assert back.undo is None  # 反向命令不再交回句柄（第一版不做重做）
    assert await w.values(pid) == ["总监"]
    history = await w.query("memory.history", {"assertion_id": asr.data["id"]})
    assert [r["value"] for r in history["revisions"]] == ["总监", "副总裁"]


async def test_undo_record_races_with_forget_discard(world: World) -> None:
    """记一条后立刻撤回：反向命令是忘掉，忘掉的事件处理器会丢弃正在撤的句柄；结果仍是办成了、
    断言没了、不抛错，留痕里多一条「删过一条记忆」。"""
    w = world
    pid = await _person(w, "赵六")
    asr = await _say(w, pid, "city", "杭州")
    back = await w.undo(asr)
    assert back.ok
    assert await w.values(pid) == []
    assert await w.query("memory.find", {"subject": pid, "include_inactive": True}) == {
        "assertions": []}
    assert asr.undo is not None
    undoables = (await w.query("governance.undoables", {}))["undoables"]
    assert asr.undo.undo_id not in {u["undo_id"] for u in undoables}
    records = (await w.query("governance.records", {"limit": 200}))["records"]
    assert [r["summary"] for r in records].count("删过一条记忆") == 1


async def test_merge_then_real_undo_splits_back(world: World) -> None:
    """验收 8（真撤回）：两位「张三」合并后断言都挂在保留者上；经 ``governance.undo`` 撤回，各回原样。"""
    w = world
    z1 = await _person(w, "张三")
    z2 = await _person(w, "张三", "老张")
    await _say(w, z1, "city", "杭州")
    await _say(w, z2, "title", "总监")
    await _say(w, z2, "occupation", "工程师")
    merged = await w.run("memory.merge_entities", {"keep_id": z1, "merge_id": z2})
    assert await w.values(z1) == ["工程师", "总监", "杭州"]
    found = (await w.query("memory.entities", {"q": "张三"}))["entities"]
    assert [e["id"] for e in found] == [z1]

    back = await w.undo(merged)
    assert back.ok
    assert await w.values(z1) == ["杭州"]
    assert await w.values(z2) == ["工程师", "总监"]
    found = (await w.query("memory.entities", {"q": "张三"}))["entities"]
    assert sorted(e["id"] for e in found) == sorted([z1, z2])
    keep = (await w.query("memory.entity", {"entity_id": z1}))["entity"]
    assert keep["aliases"] == []
