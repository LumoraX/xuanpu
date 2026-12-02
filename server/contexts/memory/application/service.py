"""``MemoryApi`` 的真实现：把实体服务与断言账本合成记忆的公开入口。

别的上下文只经 ``server/contexts/memory/api.py`` 的协议用它；命令层与导入经 ``entities_svc``、
``ledger``、``lifecycle``、``imports`` 四个属性用到协议以外的操作（改实体、证实、撤回、恢复修订、
设偏好、合并与忘掉实体、导入）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.memory.application import Limits
from server.contexts.memory.application.entities import Entities
from server.contexts.memory.application.imports import Imports
from server.contexts.memory.application.ledger import Ledger
from server.contexts.memory.application.lifecycle import EntityLifecycle
from server.contexts.memory.domain.model import to_api_entity
from server.contexts.memory.domain.predicates import normalize_predicate

if TYPE_CHECKING:
    from server.contexts.memory.api import Assertion, AssertionDraft, Entity, SubjectRef
    from server.contexts.memory.application import Clock, Provider
    from server.contexts.vault.api import VaultApi
    from server.kernel.connectors.sources import SourceDirectory
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

__all__ = ["MemoryService"]


def _missing[T](port: str) -> Provider[T]:
    """没接上的端口：用到时明说缺什么（只跑记忆契约的测试不接资料库与来源）。"""

    def get() -> T:
        """抛 ``RuntimeError``，不悄悄当作空。"""
        raise RuntimeError(f"记忆没接上{port}，用不了导入")

    return get


class MemoryService:
    """记忆的公开入口（实现 ``MemoryApi``）。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock,
                 limits: Limits | None = None, vault: Provider[VaultApi] | None = None,
                 sources: Provider[SourceDirectory] | None = None) -> None:
        """注入存储（延迟取）、时钟、每位主人的上限（缺省设计稿 5.9 的上限）、资料库与来源目录。

        资料库与来源目录只有导入要用；没给时导入抛 ``RuntimeError`` 说明缺哪个。
        """
        limits = limits if limits is not None else Limits()
        self.entities_svc = Entities(storage=storage, clock=clock, limits=limits)
        self.ledger = Ledger(storage=storage, clock=clock, limits=limits,
                             entities=self.entities_svc)
        self.lifecycle = EntityLifecycle(storage=storage, clock=clock, limits=limits,
                                         entities=self.entities_svc, ledger=self.ledger)
        self.imports = Imports(
            storage=storage, clock=clock, limits=limits, entities=self.entities_svc,
            ledger=self.ledger, lifecycle=self.lifecycle,
            vault=vault if vault is not None else _missing("资料库"),
            sources=sources if sources is not None else _missing("来源目录"))

    async def record(self, scope: Scope, draft: AssertionDraft) -> Assertion:
        """记下一条断言（出处规则见 ``domain/provenance.py``）。

        谓词按冻结契约是任意字串：先像 ``memory.record`` 命令那样归到谓词表（归不上的落成
        ``note.<原文>``），别的上下文（如管家归位事实）不必认得谓词表（I1）。
        """
        normalized = normalize_predicate(draft.predicate)
        if normalized != draft.predicate:
            draft = replace(draft, predicate=normalized)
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
