"""``MemoryApi`` 的真实现：把实体服务与断言账本合成记忆的公开入口。

别的上下文只经 ``server/contexts/memory/api.py`` 的协议用它；命令层与导入经 ``entities_svc``、
``ledger``、``lifecycle``、``imports`` 四个属性用到协议以外的操作（改实体、证实、撤回、恢复修订、
设偏好、合并与忘掉实体、导入）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

from server.contexts.memory.adapters.map_docs import MapDocs
from server.contexts.memory.application import Limits
from server.contexts.memory.application.entities import Entities
from server.contexts.memory.application.imports import Imports
from server.contexts.memory.application.ledger import Ledger
from server.contexts.memory.application.lifecycle import EntityLifecycle
from server.contexts.memory.application.projection import MapProjection
from server.contexts.memory.application.relation_map import RelationReader
from server.contexts.memory.application.semantic import SemanticSearch
from server.contexts.memory.application.vector_marks import AssertionVectors
from server.contexts.memory.domain.model import to_api_entity
from server.contexts.memory.domain.predicates import normalize_predicate

if TYPE_CHECKING:
    from server.contexts.memory.api import (
        Assertion,
        AssertionDraft,
        Contradiction,
        Entity,
        Relation,
        SubjectRef,
    )
    from server.contexts.memory.application import Clock, Provider
    from server.contexts.memory.application.semantic import VectorDeps
    from server.contexts.vault.api import VaultApi
    from server.kernel.connectors.sources import SourceDirectory
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage
    from server.kernel.storage.vector import VectorIndex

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
                 sources: Provider[SourceDirectory] | None = None,
                 relation_map: bool = False, max_hops: int = 3,
                 vectors: VectorDeps | None = None,
                 erase_index: Provider[VectorIndex] | None = None) -> None:
        """注入存储（延迟取）、时钟、每位主人的上限（缺省设计稿 5.9 的上限）、资料库与来源目录。

        资料库与来源目录只有导入要用；没给时导入抛 ``RuntimeError`` 说明缺哪个。
        ``relation_map`` 为真（第二版 ``relation_map`` 段生效）时在账本事务里维护关系版图的投影；
        为假时 ``related``、``contradictions`` 现算，账本事务与第一版逐字相同。``vectors`` 给了（且投影开着）
        时维护语义索引的标记、``semantic`` 走混合检索；没给时 ``semantic`` 退回文字检索。

        段关着时账本仍挂一个最小删除钩子（``MapProjection(erase_only=True)``）：开段那些日子留下的边、
        矛盾里的 id、向量与标记，在撤回、忘掉时照样删干净（``erase_index`` 是删向量用的索引）。
        """
        limits = limits if limits is not None else Limits()
        self.storage = storage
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
        self.projection: MapProjection | None = None
        if relation_map:
            self.projection = MapProjection(storage=storage, clock=clock,
                                            entities=self.entities_svc)
            self.entities_svc.projection = self.projection
            self.ledger.projection = self.projection
            self.lifecycle.projection = self.projection
        else:
            dropper = None if erase_index is None else AssertionVectors(
                index=erase_index, entities=self.entities_svc, maps=MapDocs())
            eraser = MapProjection(storage=storage, clock=clock, entities=self.entities_svc,
                                   erase_only=True, dropper=dropper)
            self.entities_svc.projection = eraser
            self.ledger.projection = eraser
            self.lifecycle.projection = eraser
        self.vector_hooks: AssertionVectors | None = None
        self.semantic_search: SemanticSearch | None = None
        if self.projection is not None and vectors is not None:
            self.vector_hooks = AssertionVectors(index=vectors.index, entities=self.entities_svc,
                                                 maps=self.projection.maps)
            self.projection.vectors = self.vector_hooks
            self.semantic_search = SemanticSearch(storage=storage, ledger=self.ledger,
                                                  maps=self.projection.maps, deps=vectors)
        self.relations = RelationReader(storage=storage, clock=clock, entities=self.entities_svc,
                                        projection=self.projection, max_hops=max_hops)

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
                       limit: int = 20, include_inactive: bool = False) -> list[Entity]:
        """按种类与名字找实体（不含已合并的；默认只看有效的）。"""
        found = await self.entities_svc.find(
            scope, kind=kind, q=q, limit=limit, include_inactive=include_inactive)
        return [to_api_entity(e) for e in found]

    async def entity(self, scope: Scope, entity_id: str) -> Entity | None:
        """按 id 取实体，顺着合并走到保留的那个。"""
        found = await self.entities_svc.get(scope, entity_id)
        return None if found is None else to_api_entity(found)

    # ---- 第 3 波（契约稿第 9.1 节）----

    async def related(self, scope: Scope, *, entity_id: str | None = None, text: str | None = None,
                      hops: int = 2, limit: int = 20) -> list[Relation]:
        """与一个实体（或一段文字里认出的人和事）相连的；见 ``RelationReader.related``。"""
        return await self.relations.related(scope, entity_id=entity_id, text=text, hops=hops,
                                            limit=limit)

    async def semantic(self, scope: Scope, text: str, *, limit: int = 20) -> list[Assertion]:
        """按意思找断言；没有语义索引时等于 ``find(text=…)``。"""
        return (await self.semantic_with_mode(scope, text, limit=limit))[0]

    async def semantic_with_mode(self, scope: Scope, text: str, *, limit: int = 20
                                 ) -> tuple[list[Assertion], Literal["vector", "text"]]:
        """按意思找断言，并交回这一次实际用的方式（HTTP 如实给）。"""
        if self.semantic_search is None:
            return await self.find(scope, text=text, limit=limit), "text"
        return await self.semantic_search.search(scope, text, limit=limit)

    async def semantic_mode(self, scope: Scope) -> Literal["vector", "text"]:
        """语义检索现在用的是向量还是文字。"""
        if self.semantic_search is None:
            return "text"
        return await self.semantic_search.mode(scope)

    async def contradictions(self, scope: Scope, *, subject: str | None = None,
                             state: Literal["open", "resolved", "all"] = "open"
                             ) -> list[Contradiction]:
        """说法对不上的地方（单值谓词）；段关着交回空。"""
        return await self.relations.contradictions(scope, subject=subject, state=state)

    async def semantic_status(self, scope: Scope) -> dict[str, object]:
        """``memory.semantic_status``：语义检索为什么开着或没开（段关着为 ``off``）。"""
        if self.semantic_search is None:
            return {"mode": "text", "reason": "off", "model": None, "eligible": 0,
                    "indexed": 0, "max_rows": 0}
        return await self.semantic_search.status(scope)

    def ledger_store(self) -> DocumentStore:
        """事务外读用的文档存储（已提交的数据）。"""
        return self.storage().documents
