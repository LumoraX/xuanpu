"""委托的假实现：状态按规范的五个名字流转，按主人隔离。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from itertools import count
from typing import TYPE_CHECKING

from server.contexts.steward.commission.api import Blocker, Commission, CommissionStep
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.scope import Scope


class FakeCommission:
    """内存版 ``CommissionApi``。"""

    def __init__(self, storage: MemoryStorage | None = None, *,
                 clock: Callable[[], datetime] | None = None) -> None:
        """可共用存储与注入时钟。"""
        self._items = DocBox(storage or MemoryStorage(), "steward_commissions")
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ids = count(1)

    async def open(self, scope: Scope, brief: str, *, source_message_id: str) -> Commission:
        """接下一件，状态 opened。"""
        now = self._clock()
        item = Commission(f"cm_{next(self._ids)}", brief, "opened", source_message_id, now, now,
                          None, None, None)
        await self._items.put(scope, item.id, item)
        return item

    async def get(self, scope: Scope, commission_id: str) -> Commission | None:
        """取委托；没有返回 None。"""
        found: Commission | None = await self._items.get(scope, commission_id)
        return found

    async def _live(self, scope: Scope, commission_id: str) -> Commission:
        """取未收口的委托；没有抛 NotFoundError，已收口抛 ConflictError。"""
        item = await self.get(scope, commission_id)
        if item is None:
            raise NotFoundError(f"没有委托 {commission_id}")
        if item.state == "closed":
            raise ConflictError(f"委托 {commission_id} 已收口")
        return item

    async def advance(self, scope: Scope, commission_id: str,
                      step: CommissionStep) -> Commission:
        """按 ``CommissionApi`` 文档里的转换表走一步；不合规则抛 ConflictError。"""
        item = await self._live(scope, commission_id)
        if step.kind == "progress":
            state = "dispatched" if item.state == "blocked" else item.state
        elif step.kind == "dispatched" and item.state in ("opened", "blocked"):
            state = "dispatched"
        elif step.kind == "accepted" and item.state == "dispatched":
            state = "accepted"
        else:
            raise ConflictError(f"委托 {commission_id} 在 {item.state} 不能走 {step.kind}")
        item = replace(item, state=state, last_step=step, blocker=None, updated_at=self._clock())
        await self._items.put(scope, item.id, item)
        return item

    async def block(self, scope: Scope, commission_id: str, blocker: Blocker) -> Commission:
        """opened、dispatched 才能卡住。"""
        item = await self._live(scope, commission_id)
        if item.state not in ("opened", "dispatched"):
            raise ConflictError(f"委托 {commission_id} 在 {item.state} 不能卡住")
        item = replace(item, state="blocked", blocker=blocker, updated_at=self._clock())
        await self._items.put(scope, item.id, item)
        return item

    async def close(self, scope: Scope, commission_id: str, outcome: str) -> Commission:
        """收口。"""
        item = replace(await self._live(scope, commission_id), state="closed", outcome=outcome,
                       updated_at=self._clock())
        await self._items.put(scope, item.id, item)
        return item

    async def open_commissions(self, scope: Scope) -> list[Commission]:
        """还没收口的，按接到时间排。"""
        items: list[Commission] = await self._items.all(scope)
        return sorted((c for c in items if c.state != "closed"), key=lambda c: c.opened_at)
