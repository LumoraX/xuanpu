"""账本读的一半：按 id 取、修订历史、``find``、偏好（设计稿 5.3 第 6 条、5.5、5.7）。

``Ledger`` 继承它；这里只读存储，不开事务。每次读都直读存储、不缓存，所以记下的下一次调用
就看得到。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION, MemoryIndex
from server.contexts.memory.application._assertions import rank_key, text_hits
from server.contexts.memory.application.entities import names_of
from server.contexts.memory.domain.model import history_to_api, to_api
from server.contexts.memory.domain.names import normalize
from server.contexts.memory.domain.provenance import sort_key
from server.kernel.errors import InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.memory.api import Assertion, SubjectRef
    from server.contexts.memory.application import Provider
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.domain.model import AssertionRecord, Revision
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage

__all__ = ["Finder"]

_SEARCH_FLOOR = 100
"""按文字找断言时检索至少取多少条命中，再按出处与二元组打分重排。"""


class Finder:
    """断言的读：``get``、``history``、``find``、``preferences``。"""

    def __init__(self, *, storage: Provider[Storage], entities: Entities) -> None:
        """注入存储（延迟取）与实体服务。"""
        self._storage = storage
        self._entities = entities
        self._docs = MemoryDocuments()

    async def _load(self, store: DocumentStore, scope: Scope,
                    assertion_id: str) -> tuple[AssertionRecord, int]:
        """读一条断言与版本；本主人名下没有抛 ``NotFoundError``。"""
        found = await self._docs.assertion(store, scope, assertion_id)
        if found is None:
            raise NotFoundError("断言不存在")
        return found

    async def get(self, scope: Scope, assertion_id: str) -> AssertionRecord:
        """按 id 取断言的当前状态；没有抛 ``NotFoundError``。"""
        return (await self._load(self._storage().documents, scope, assertion_id))[0]

    async def history(self, scope: Scope, assertion_id: str) -> list[Revision]:
        """一条断言的全部修订，按记录时间正序；没有这条断言抛 ``NotFoundError``。"""
        store = self._storage().documents
        await self._load(store, scope, assertion_id)
        return await self._docs.revisions_of(store, scope, assertion_id)

    async def preferences(self, scope: Scope) -> list[Assertion]:
        """主人在用的偏好，按出处与新旧排序；每次直读存储。"""
        rows = await self._docs.all_assertions(self._storage().documents, scope, where={
            "is_preference": True, "state": "active"})
        return [to_api(a) for a in sorted((a for a, _ in rows), key=sort_key)]

    async def find(self, scope: Scope, *, subject: str | SubjectRef | None = None,
                   text: str | None = None, limit: int = 20,
                   include_inactive: bool = False) -> list[Assertion]:
        """按主语与文字找断言，按出处排序（主人说的、已证实、待核实、推演）。

        - ``subject``：实体 id、``"self"`` 或引用；只读解析、不建实体，解析不到返回空。
        - ``text``：名字或别名与它精确相同的实体的断言，并上 ``memory.assertion`` 的检索命中；
          同时给了 ``subject`` 时取交集。同出处内按中文二元组相似度降序。
        - ``include_inactive``：连同已撤回的，与每条的每个旧修订（``state="corrected"``）。

        Raises:
            InvalidRequestError: ``limit`` 小于 1，或 ``text`` 是空白。
            AmbiguousSubject: 引用匹配到不止一个实体。
        """
        if limit < 1:
            raise InvalidRequestError("limit 至少为 1")
        if text is not None and not normalize(text):
            raise InvalidRequestError("检索词不能为空")
        store = self._storage().documents
        states = ["active", "retracted"] if include_inactive else ["active"]
        if subject is not None:
            rows = await self._by_subject(store, scope, subject, text, states)
        elif text is not None:
            rows = await self._by_text(store, scope, text, states, limit)
        else:
            rows = [a for a, _ in await self._docs.all_assertions(
                store, scope, where={"state": {"$in": states}})]
        names, active_subjects = await self._subject_meta(store, scope, rows)
        if subject is None and not include_inactive:
            rows = [a for a in rows if a.current.subject_id in active_subjects]
        rows.sort(key=lambda a: rank_key(a, text, names[a.current.subject_id]))
        return await self._expand(store, scope, rows, limit, include_inactive=include_inactive)

    async def _of_subjects(self, store: DocumentStore, scope: Scope, ids: Sequence[str],
                           states: list[str]) -> list[AssertionRecord]:
        """这些主语的断言（限定状态）。"""
        if not ids:
            return []
        rows = await self._docs.all_assertions(store, scope, where={
            "subject_id": {"$in": list(ids)}, "state": {"$in": states}})
        return [a for a, _ in rows]

    async def _by_subject(self, store: DocumentStore, scope: Scope, subject: str | SubjectRef,
                          text: str | None, states: list[str]) -> list[AssertionRecord]:
        """按主语找；给了文字就只留命中的（主语名字精确就是这段文字时全留）。"""
        ent = await self._entities.lookup_subject(store, scope, subject)
        if ent is None:
            return []
        rows = await self._of_subjects(store, scope, [ent.id], states)
        if text is None or normalize(text) in names_of(ent):
            return rows
        return [a for a in rows if text_hits(text, a, ent.name)]

    async def _by_text(self, store: DocumentStore, scope: Scope, text: str, states: list[str],
                       limit: int) -> list[AssertionRecord]:
        """按文字找：精确名字匹配到的实体的断言，并上检索命中（检索里只有在用的）。"""
        exact = await self._entities.exact(store, scope, text)
        rows = await self._of_subjects(store, scope, [e.id for e in exact], states)
        seen = {a.id for a in rows}
        hits = await MemoryIndex(self._storage().index).search(
            scope, NS_ASSERTION, normalize(text), limit=max(limit * 4, _SEARCH_FLOOR))
        for hit in hits:
            if hit.id in seen:
                continue
            found = await self._docs.assertion(store, scope, hit.id)
            # 索引是派生数据：文档刚被删掉时命中可能还在，跳过即可（不是吞错）
            if found is not None and found[0].state in states:
                seen.add(hit.id)
                rows.append(found[0])
        return rows

    async def _subject_meta(self, store: DocumentStore, scope: Scope,
                            rows: Sequence[AssertionRecord]
                            ) -> tuple[dict[str, str], set[str]]:
        """各断言主语的名字与仍在用（active）的主语集合；主语实体不见了是记账坏了，抛 ``RuntimeError``。"""
        names: dict[str, str] = {}
        active: set[str] = set()
        for a in rows:
            sid = a.current.subject_id
            if sid in names:
                continue
            ent = await self._entities.lookup(store, scope, sid)
            if ent is None:
                raise RuntimeError("断言的主语实体不见了：记账坏了")
            names[sid] = ent.name
            if ent.state == "active":
                active.add(sid)
        return names, active

    async def _expand(self, store: DocumentStore, scope: Scope, rows: Sequence[AssertionRecord],
                      limit: int, *, include_inactive: bool) -> list[Assertion]:
        """转成对外值；``include_inactive`` 时每条后面跟它的旧修订（新的在前），截到 ``limit``。"""
        out: list[Assertion] = []
        for a in rows:
            if len(out) >= limit:
                break
            out.append(to_api(a))
            if include_inactive:
                older = [r for r in await self._docs.revisions_of(store, scope, a.id)
                         if r.id != a.current.id]
                out.extend(history_to_api(a, r) for r in reversed(older))
        return out[:limit]

