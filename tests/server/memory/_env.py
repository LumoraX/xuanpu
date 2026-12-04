"""记忆命令测试的共用环境：表判闸门 + 内存命令总线 + 假撤回 + 真 ``MemoryService``。

不经组合根：命令与查询直接登记进总线，撤回登记处是 ``FakeUndo``（撤回时把反向命令交回总线）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Any

from server.contexts.memory.application.commands import MemoryCommands
from server.contexts.memory.application.map_commands import MapCommands
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.forms import command_specs, query_specs
from server.contexts.memory.forms_map import map_command_specs, map_query_specs
from server.kernel.commands import InMemoryCommandBus
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeSourceDirectory
from tests.fakes.vault import FakeVault

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.scope import Label, Scope

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
"""主人 A 名下的管家：不是主人本人，派发命令要如实给来源与标签。"""


class Env:
    """一套接好的命令环境；``clock`` 管撤回期限，记忆的时钟每读一次往后走一微秒。"""

    def __init__(self, *, relation_map: bool = False) -> None:
        """造齐闸门、总线、撤回、存储、资料库、来源目录与记忆服务，登记本线命令与查询。

        ``relation_map`` 为真时投影开着，另登记关系版图的命令与查询（N5）。
        """
        self.clock = FakeClock(T0)
        ticks = count(1)

        def now() -> datetime:
            """假时钟的当前时间加一个递增的微秒数：同一时刻的两次修订也分得出先后。"""
            return self.clock.now + timedelta(microseconds=next(ticks))

        self.st = MemoryStorage(clock=now)
        self.gate = TableGate(FakeBudget())
        self.bus = InMemoryCommandBus(self.gate)
        self.undo = FakeUndo(self.clock, self.bus)
        self.vault = FakeVault()
        self.directory = FakeSourceDirectory()
        self.mem = MemoryService(storage=lambda: self.st, clock=now,
                                 vault=lambda: self.vault, sources=lambda: self.directory,
                                 relation_map=relation_map)
        self.commands = MemoryCommands(service=lambda: self.mem, undo=lambda: self.undo)
        for spec in command_specs(self.commands):
            self.bus.register(spec)
        for query in query_specs(lambda: self.mem):
            self.bus.register_query(query)
        if relation_map:
            maps = MapCommands(service=lambda: self.mem, undo=lambda: self.undo)
            for spec in map_command_specs(maps):
                self.bus.register(spec)
            for query in map_query_specs(lambda: self.mem):
                self.bus.register_query(query)

    async def run(self, name: str, payload: dict[str, Any], scope: Scope = A,
                  **kw: Any) -> CommandResult:
        """派发一条命令，交回结果（不断言成败）。"""
        return await self.bus.dispatch(scope, name, payload, **kw)

    async def ok(self, name: str, payload: dict[str, Any], scope: Scope = A,
                 **kw: Any) -> CommandResult:
        """派发一条命令并断言办成了。"""
        result = await self.run(name, payload, scope, **kw)
        assert result.ok, result.reason
        return result

    async def undo_it(self, result: CommandResult, scope: Scope = A) -> CommandResult:
        """撤回一次命令并断言撤成了。"""
        assert result.undo is not None
        back = await self.undo.undo(scope, result.undo.undo_id)
        assert back.ok, back.reason
        return back

    async def query(self, name: str, params: dict[str, Any], scope: Scope = A) -> Any:
        """执行一条查询。"""
        return await self.bus.query(scope, name, params)

    async def file(self, data: str, *, name: str, content_type: str,
                   scope: Scope = A, label: Label = OWNER_LABEL) -> str:
        """往资料库放一个文件（缺省标主人），交回文件 id。"""
        ref = await self.vault.store(scope, name, data.encode(), content_type, label=label)
        return ref.id

    async def collections(self, scope: Scope = A) -> dict[str, int]:
        """本主人每个集合的文档数。"""
        out: dict[str, int] = {}
        for collection in await self.st.collections(scope):
            page = await self.st.documents.query(scope, collection, limit=1000)
            if page.items:
                out[collection] = len(page.items)
        return out

    def last_decision(self) -> str:
        """闸门最近一次判定的判定号。"""
        return list(self.gate.decisions)[-1]
