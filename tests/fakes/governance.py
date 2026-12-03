"""治理的假实现：等定的事与留痕由测试放进去，撤回登记在案。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.commands import CommandResult
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from server.contexts.governance.api import PendingDecision, Record
    from server.kernel.scope import Scope


class FakeGovernance:
    """内存版 ``GovernanceApi``。"""

    def __init__(self, storage: MemoryStorage | None = None) -> None:
        """可共用存储。"""
        storage = storage or MemoryStorage()
        self._decisions = DocBox(storage, "governance_decisions")
        self._records = DocBox(storage, "governance_records")
        self._undone = DocBox(storage, "governance_undone")

    async def add_decision(self, scope: Scope, decision: PendingDecision) -> None:
        """测试用：放进一件等定的事。"""
        await self._decisions.put(scope, decision.decision_id, decision)

    async def add_record(self, scope: Scope, record: Record) -> None:
        """测试用：放进一条留痕；id 重复抛 ConflictError。"""
        if await self._records.get(scope, record.id) is not None:
            raise ConflictError(f"留痕 {record.id} 已存在")
        await self._records.put(scope, record.id, record)

    async def pending_decisions(self, scope: Scope) -> list[PendingDecision]:
        """等主人定的事，按创建时间排。"""
        items: list[PendingDecision] = await self._decisions.all(scope)
        return sorted(items, key=lambda d: d.created_at)

    async def records(self, scope: Scope, *, after: str | None = None,
                      limit: int = 50) -> list[Record]:
        """新的在前（``at``、``id`` 倒序）；``after`` 是上一页最后一条的 id。"""
        items: list[Record] = await self._records.all(scope)
        items.sort(key=lambda r: (r.at, r.id), reverse=True)
        if after is not None:
            ids = [r.id for r in items]
            if after not in ids:
                raise NotFoundError(f"没有留痕 {after}")
            items = items[ids.index(after) + 1:]
        return items[:limit]

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """撤回，交回 ``ok=True`` 的结果；不认识的 undo_id 抛 NotFoundError，撤过的抛 ConflictError。"""
        items: list[Record] = await self._records.all(scope)
        if all(r.undo_id != undo_id for r in items):
            raise NotFoundError(f"没有可撤回的 {undo_id}")
        if await self._undone.get(scope, undo_id) is not None:
            raise ConflictError(f"{undo_id} 已撤回过")
        await self._undone.put(scope, undo_id, True)
        return CommandResult(ok=True, data={"undo_id": undo_id})

    async def undone(self, scope: Scope) -> set[str]:
        """测试用：已撤回的 undo_id。"""
        return {r.undo_id for r in await self._records.all(scope)
                if r.undo_id and await self._undone.get(scope, r.undo_id)}
