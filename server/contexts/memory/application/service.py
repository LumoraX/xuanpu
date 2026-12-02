"""``MemoryApi`` 的真实现：把实体服务与断言账本合成记忆的公开入口。

别的上下文只经 ``server/contexts/memory/api.py`` 的协议用它；命令层与导入经 ``entities_svc``、
``ledger`` 两个属性用到协议以外的操作（改实体、证实、撤回、恢复修订、设偏好）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.memory.application import Limits
from server.contexts.memory.application.entities import Entities
from server.contexts.memory.application.ledger import Ledger
from server.contexts.memory.domain.model import to_api_entity

if TYPE_CHECKING:
    from server.contexts.memory.api import Assertion, AssertionDraft, Entity, SubjectRef
    from server.contexts.memory.application import Clock, Provider
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

__all__ = ["MemoryService"]


class MemoryService:
    """记忆的公开入口（实现 ``MemoryApi``）。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock,
                 limits: Limits | None = None) -> None:
        """注入存储（延迟取）、时钟与每位主人的上限（缺省设计稿 5.9 的上限）。"""
        self._limits = limits if limits is not None else Limits()
        self.entities_svc = Entities(storage=storage, clock=clock, limits=self._limits)
        self.ledger = Ledger(storage=storage, clock=clock, limits=self._limits,
                             entities=self.entities_svc)

    async def record(self, scope: Scope, draft: AssertionDraft) -> Assertion:
        """记下一条断言（出处规则见 ``domain/provenance.py``）。"""
        return await self.ledger.record(scope, draft)

    async def find(self, scope: Scope, *, subject: str | SubjectRef | None = None,
                   text: str | None = None, limit: int = 20,
                   include_inactive: bool = False) -> list[Assertion]:
        """按主语与文字找断言，主人说的在前。"""
        return await self.ledger.find(scope, subject=subject, text=text, limit=limit,
                                      include_inactive=include_inactive)

    async def correct(self, scope: Scope, assertion_id: str, new_value: str) -> Assertion:
        """改正一条断言：同一个 id、新的修订号。"""
        return await self.ledger.correct(scope, assertion_id, new_value)

    async def forget(self, scope: Scope, assertion_id: str) -> None:
        """忘掉一条断言（真删，只留一条「删过一条」的事件）。"""
        await self.ledger.forget(scope, assertion_id)

    async def preferences(self, scope: Scope) -> list[Assertion]:
        """主人在用的偏好；每次直读存储。"""
        return await self.ledger.preferences(scope)

    async def entities(self, scope: Scope, *, kind: str | None = None, q: str | None = None,
                       limit: int = 20) -> list[Entity]:
        """按种类与名字找实体（不含已合并的）。"""
        found = await self.entities_svc.find(scope, kind=kind, q=q, limit=limit)
        return [to_api_entity(e) for e in found]

    async def entity(self, scope: Scope, entity_id: str) -> Entity | None:
        """按 id 取实体，顺着合并走到保留的那个。"""
        found = await self.entities_svc.get(scope, entity_id)
        return None if found is None else to_api_entity(found)
