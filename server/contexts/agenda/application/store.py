"""事务的存储助手：按种类读文档、按 id 前缀查标签，以及一次事务里写完文档与事件。

全部用通用文档存储（设计稿 5.7）：每种条目一个集合，写进正本的条目只在 ``agenda.link`` 留链接。
读走 ``Storage.documents``（只读，看不到别的主人）；写只经 ``commit``，文档改动与事件在同一个
``unit_of_work`` 里提交，事件 payload 不合模型时整个事务回滚、文档也不落。

注意：同一个任务里事务开着时再开 ``unit_of_work`` 会抛 ``RuntimeError``（存储端口第 14 条），
所以 ``commit`` 不能在别的事务里调用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel

from server.contexts.agenda.domain.records import EXTERNAL_PREFIX

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, Storage

Kind = Literal["todo", "event", "reminder", "matter", "commitment", "invitation", "link"]
"""事务的文档种类：六种条目，外加写进正本的条目的链接。"""

COLLECTIONS: dict[Kind, str] = {
    "todo": "agenda.todo",
    "event": "agenda.event",
    "reminder": "agenda.reminder",
    "matter": "agenda.matter",
    "commitment": "agenda.commitment",
    "invitation": "agenda.invitation",
    "link": "agenda.link",
}
"""种类 → 文档集合名。"""

ITEM_KINDS: tuple[Kind, ...] = (
    "todo", "event", "reminder", "matter", "commitment", "invitation")
"""条目种类（不含链接）。"""

_PREFIXES: dict[str, Kind] = {
    "td": "todo",
    "ev": "event",
    "rm": "reminder",
    "mt": "matter",
    "cm": "commitment",
    "iv": "invitation",
}
"""本地 id 前缀 → 种类。"""

_PAGE_SIZE = 100
"""``AgendaStore.all`` 每次向存储要的条数。"""


def kind_of(ref: str) -> Kind:
    """按 id 前缀定种类：``ext:`` 开头是链接，``td_``、``ev_`` 等是本地条目。

    Raises:
        ValueError: 前缀不认识（不是事务的 id）。
    """
    if ref.startswith(EXTERNAL_PREFIX):
        return "link"
    prefix, sep, rest = ref.partition("_")
    kind = _PREFIXES.get(prefix)
    if not sep or not rest or kind is None:
        raise ValueError(f"认不出 id 的前缀，不是事务的条目：{ref!r}")
    return kind


class AgendaStore:
    """事务文档的只读助手：按种类取一条、取全部、查标签、按旧本地 id 找链接。"""

    def __init__(self, storage: Storage) -> None:
        """注入存储。"""
        self._storage = storage

    async def get(self, scope: Scope, kind: Kind, id: str) -> Document | None:
        """按种类与 id 取一条；不存在（或属于别的主人）返回 None。"""
        return await self._storage.documents.get(scope, COLLECTIONS[kind], id)

    async def all(self, scope: Scope, kind: Kind, where: Mapping[str, Any] | None = None,
                  order_by: str | None = None) -> list[Document]:
        """按条件取这一种的全部文档：一页一页翻到底，不截断。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope, COLLECTIONS[kind], where=where, order_by=order_by,
                limit=_PAGE_SIZE, after=after)
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    async def label_of(self, scope: Scope, ref: str) -> Label | None:
        """一条条目存下时带的标签：按 id 前缀定集合，``ext:`` 查链接；没有返回 None。

        Raises:
            ValueError: 前缀不认识。
        """
        doc = await self.get(scope, kind_of(ref), ref)
        return None if doc is None else doc.label

    async def link_for_local(self, scope: Scope, local_id: str) -> Document | None:
        """写进正本之前用的本地 id 对应的链接（重试成功后旧 id 仍认得）；没有返回 None。"""
        found = await self._storage.documents.query(
            scope, COLLECTIONS["link"], where={"local_id": local_id}, limit=1)
        return found.items[0] if found.items else None


@dataclass(frozen=True)
class Put:
    """事务里的一次写：``expected_version=None`` 表示新建（已存在抛 ``VersionConflict``）。"""

    kind: Kind
    id: str
    body: dict[str, Any]
    label: Label
    expected_version: int | None


@dataclass(frozen=True)
class Delete:
    """事务里的一次真删：版本不符抛 ``VersionConflict``，不存在抛 ``NotFound``。"""

    kind: Kind
    id: str
    expected_version: int


@dataclass(frozen=True)
class Emit:
    """事务里的一条事件：``payload`` 可以是映射或事件模型，落库前按登记的模型再校验一次。"""

    type: str
    payload: Mapping[str, Any] | BaseModel
    label: Label

    def payload_dict(self) -> Mapping[str, Any]:
        """交给 ``EventAppender.append`` 的映射：模型按 JSON 形状导出。"""
        if isinstance(self.payload, BaseModel):
            return self.payload.model_dump(mode="json", by_alias=True)
        return self.payload


async def commit(storage: Storage, scope: Scope, *, puts: Iterable[Put] = (),
                 deletes: Iterable[Delete] = (), emits: Iterable[Emit] = ()) -> None:
    """在一个 ``unit_of_work`` 里先删、再写、最后登记事件，一起提交。

    先删后写，所以同一个 id 可以在一次提交里删掉再新建。任何一步抛错（版本冲突、事件名没登记、
    payload 不合模型）都从这里原样抛出，整个事务回滚，文档与事件都不落。
    """
    async with storage.unit_of_work(scope) as uow:
        for delete in deletes:
            await uow.documents.delete(scope, COLLECTIONS[delete.kind], delete.id,
                                       expected_version=delete.expected_version)
        for put in puts:
            await uow.documents.put(scope, COLLECTIONS[put.kind], put.id, put.body,
                                    label=put.label, expected_version=put.expected_version)
        for emit in emits:
            uow.events.append(emit.type, emit.payload_dict(), label=emit.label)


__all__ = [
    "COLLECTIONS",
    "ITEM_KINDS",
    "AgendaStore",
    "Delete",
    "Emit",
    "Kind",
    "Put",
    "commit",
    "kind_of",
]
