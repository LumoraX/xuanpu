"""向量标记的钩子（N5 设计稿 5.5「什么进索引」「建索引的时机」、5.7）。

账本事务里：合格的断言写 ``vector_mark(state="dirty")``，等定时工作（``vector_sweep.py``）去向量化；
撤回、忘掉、变得不合格的同一事务里直接删向量与标记（SQL 两份索引的写跟着事务走），所以忘掉的内容
不会留在向量里。标记里只有修订号、正文哈希与主语 id，不放正文。

什么进索引：在用；可信度不是外部；敏感度不是 secret；谓词不是敏感事（住址、健康、家庭、财务）、
不是联系方式、不是偏好。正文是 L7 的 ``assertion_text``（待核实的只放值），截到 2,000 字。
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Protocol

from server.contexts.memory.adapters.index import NS_ASSERTION, assertion_text
from server.contexts.memory.adapters.map_docs import VectorMark
from server.contexts.memory.domain.predicates import is_preference, is_sensitive
from server.kernel.models.ports import EMBED_MAX_CHARS

if TYPE_CHECKING:
    from server.contexts.memory.adapters.map_docs import MapDocs
    from server.contexts.memory.application import Provider
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.domain.model import AssertionRecord
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, UnitOfWork
    from server.kernel.storage.vector import VectorIndex

__all__ = ["AssertionVectors", "VectorMarks", "eligible", "text_sha", "vector_text"]


class VectorMarks(Protocol):
    """投影调的向量标记钩子。"""

    async def assertion_changed(self, uow: UnitOfWork, scope: Scope,
                                old: AssertionRecord | None,
                                new: AssertionRecord | None) -> None:
        """一条断言变了：合格的标脏，不合格的或撤回、忘掉的删向量与标记。"""
        ...


def eligible(rec: AssertionRecord) -> bool:
    """这条断言能不能进语义索引。"""
    cur = rec.current
    return (rec.state == "active" and cur.label.trust != "external"
            and cur.label.sensitivity != "secret" and not is_sensitive(cur.predicate)
            and not cur.predicate.startswith("contact.") and not is_preference(cur.predicate))


def vector_text(rec: AssertionRecord, subject_name: str) -> str:
    """向量化的正文：与文字检索同一句，截到 2,000 字。"""
    return assertion_text(rec, subject_name)[:EMBED_MAX_CHARS]


def text_sha(text: str) -> str:
    """正文的 sha256（标记里只放它）。"""
    return hashlib.sha256(text.encode()).hexdigest()


class AssertionVectors:
    """``VectorMarks`` 的实现。"""

    def __init__(self, *, index: Provider[VectorIndex], entities: Entities,
                 maps: MapDocs) -> None:
        """注入向量索引（延迟取）、实体服务与投影文档。"""
        self._index = index
        self._entities = entities
        self._maps = maps

    async def text_of(self, store: DocumentStore, scope: Scope, rec: AssertionRecord) -> str:
        """一条断言向量化用的正文；主语实体不见了是记账坏了。"""
        subject = await self._entities.lookup(store, scope, rec.current.subject_id)
        if subject is None:
            raise RuntimeError("断言的主语实体不见了：记账坏了")
        return vector_text(rec, subject.name)

    async def drop(self, uow: UnitOfWork, scope: Scope, assertion_id: str) -> None:
        """同一事务里删向量与标记。"""
        await self._index().delete(scope, NS_ASSERTION, assertion_id)
        await self._maps.delete_mark(uow, scope, assertion_id)

    async def assertion_changed(self, uow: UnitOfWork, scope: Scope,
                                old: AssertionRecord | None,
                                new: AssertionRecord | None) -> None:
        """见模块说明。"""
        rec = new if new is not None else old
        if rec is None:
            return
        if new is None or not eligible(new):
            await self.drop(uow, scope, rec.id)
            return
        sha = text_sha(await self.text_of(uow.documents, scope, new))
        mark = await self._maps.mark(uow.documents, scope, new.id)
        if mark is not None and mark.text_sha == sha and mark.revision_id == new.current.id:
            return
        await self._maps.put_mark(uow, scope, VectorMark(
            id=new.id, revision_id=new.current.id, text_sha=sha,
            model=None if mark is None else mark.model, state="dirty",
            subject_id=new.current.subject_id, label=new.current.label))
