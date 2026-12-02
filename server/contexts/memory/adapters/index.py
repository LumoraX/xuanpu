"""记忆的检索适配：实体、断言、笔记三个 ``TextIndex`` 命名空间。

索引是派生数据：事务开着时写索引属于这个事务（存储约定第 14 条，提交后可见、回滚作废），
所以调用方在事务里直接用 ``storage.index`` 构造本类即可。``fields`` 只放 id，不放值或名字。

断言的正文规则（设计稿 5.7、ADR 0037 第 6 条：外部内容不进索引）：

- 出处是 ``pending``，或标签是外部的：只放值（那一句摘要），不放主语名与谓词；
- 其余：「主语名 谓词中文名 值」。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.memory.domain.predicates import predicate_text

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.contexts.memory.domain.model import AssertionRecord, EntityRecord
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Hit, TextIndex

__all__ = ["NAMESPACES", "NS_ASSERTION", "NS_ENTITY", "NS_NOTE", "MemoryIndex",
           "assertion_text", "entity_text"]

NS_ENTITY = "memory.entity"
NS_ASSERTION = "memory.assertion"
NS_NOTE = "memory.note"
NAMESPACES: tuple[str, ...] = (NS_ENTITY, NS_ASSERTION, NS_NOTE)


def entity_text(e: EntityRecord) -> str:
    """实体的索引正文：名字加别名，空白分开。"""
    return " ".join((e.name, *e.aliases))


def assertion_text(a: AssertionRecord, subject_name: str) -> str:
    """断言的索引正文：待核实或外部的只放值，其余放「主语名 谓词中文名 值」。"""
    cur = a.current
    if cur.provenance == "pending" or cur.label.trust == "external":
        return cur.value
    return f"{subject_name} {predicate_text(cur.predicate)} {cur.value}"


def _check_namespace(namespace: str) -> None:
    """只认本线的三个命名空间，别的抛 ``ValueError``（防止读写到别的线的索引）。"""
    if namespace not in NAMESPACES:
        raise ValueError("不是记忆的检索命名空间")


class MemoryIndex:
    """记忆三个检索命名空间的读写。"""

    def __init__(self, index: TextIndex) -> None:
        """引用存储的全文检索。"""
        self._index = index

    async def put_entity(self, scope: Scope, e: EntityRecord) -> None:
        """建或替换一个实体的索引（名字与别名）。"""
        await self._index.upsert(scope, NS_ENTITY, e.id, entity_text(e), fields={})

    async def put_assertion(self, scope: Scope, a: AssertionRecord, subject_name: str) -> None:
        """建或替换一条断言的索引；``fields`` 只放主语 id。"""
        await self._index.upsert(scope, NS_ASSERTION, a.id, assertion_text(a, subject_name),
                                 fields={"subject_id": a.current.subject_id})

    async def put_note(self, scope: Scope, note_id: str, text: str,
                       fields: Mapping[str, str]) -> None:
        """建或替换一块笔记的索引；``fields`` 由调用方给（只放 id，如 ``file_id``）。"""
        await self._index.upsert(scope, NS_NOTE, note_id, text, fields=fields)

    async def remove(self, scope: Scope, namespace: str, id: str) -> None:  # noqa: A002
        """删一条索引；不存在是空操作。"""
        _check_namespace(namespace)
        await self._index.remove(scope, namespace, id)

    async def search(self, scope: Scope, namespace: str, q: str, *,
                     limit: int = 20) -> list[Hit]:
        """在一个命名空间里检索，按相关度从高到低；空查询照存储约定抛 ``ValueError``。"""
        _check_namespace(namespace)
        return await self._index.search(scope, namespace, q, limit=limit)
