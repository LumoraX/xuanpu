"""认名字用的名册：一位主人一个隔间里认得的名字（实体名、别名、任职写成名字的名字节点）。

投影每写一条随手记都要在值里找名字、每写一条任职都要看名字对不对得上组织；每次翻全部实体太贵
（通讯录导入是成百上千条），所以名册在进程里缓存：实体新建、改名、合并、拆开、忘掉与任职变了时由投影
钩子作废，另有 60 秒的有效期兜住多进程部署里别的进程的改动（最坏是一分钟内少认一条推演的提及边）。
名册只从已提交的数据建：事务回滚了的实体不会混进来。
"""

from __future__ import annotations

import time
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.application.entities import names_of
from server.contexts.memory.domain.mentions import NameMatcher
from server.contexts.memory.domain.model import SELF_ID
from server.contexts.memory.domain.names import normalize
from server.contexts.memory.domain.relations import compartment_key, name_node_id

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.memory.application import Provider
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage

__all__ = ["BOOK_TTL_SECONDS", "NameBook", "NameBooks"]

BOOK_TTL_SECONDS = 60.0
"""名册在进程里最多用多久就重建。"""
MAX_BOOKS = 256
"""进程里至多留几本名册（最久未用的先丢）：注销了的主人的名字不会一直留在内存里。"""


@dataclass
class NameBook:
    """一个隔间的名册。

    Attributes:
        matcher: 名字匹配器（实体与名字节点）。
        exact: 规范化名字 → 名字或别名与它相同的实体（id，种类），按建立时间。
        name_values: 任职写成名字的那些值（名字节点的名字）。
    """

    names: list[tuple[str, str]]
    exact: dict[str, list[tuple[str, str]]] = field(default_factory=dict)
    name_values: list[str] = field(default_factory=list)
    _matcher: NameMatcher | None = field(default=None, init=False)

    @property
    def matcher(self) -> NameMatcher:
        """名字匹配器（名字变了之后第一次用时重造）。"""
        if self._matcher is None:
            self._matcher = NameMatcher(self.names)
        return self._matcher

    def add(self, names: list[tuple[str, str]], *, kind: str | None = None,
            value: str | None = None) -> None:
        """事务里新出现的名字先加进来（同一事务后面的写认得它）；``kind`` 给了是实体。"""
        self.names.extend(names)
        if kind is not None:
            for name, node in names:
                self.exact.setdefault(normalize(name), []).append((node, kind))
        if value is not None and value not in self.name_values:
            self.name_values.append(value)
        self._matcher = None

    def entity(self, name: str, kind: str | None = None) -> str | None:
        """名字对得上的唯一实体（给了种类只看这一种）；没有或不止一个为 None。"""
        found = [eid for eid, k in self.exact.get(normalize(name), []) if kind in (None, k)]
        return found[0] if len(found) == 1 else None

    def node_name(self, node_id: str, scope: Scope) -> str | None:
        """名字节点的显示名。"""
        for value in self.name_values:
            if name_node_id(scope.compartment, value) == node_id:
                return value
        return None


class NameBooks:
    """名册缓存：按（主人，隔间）。"""

    def __init__(self, storage: Provider[Storage], *,
                 now: Callable[[], float] = time.monotonic) -> None:
        """注入存储与单调时钟。"""
        self._storage = storage
        self._now = now
        self._docs = MemoryDocuments()
        self._books: OrderedDict[tuple[str, str], tuple[float, NameBook]] = OrderedDict()

    def invalidate(self, scope: Scope) -> None:
        """作废这位主人的全部名册（名字变了）。"""
        for key in [k for k in self._books if k[0] == scope.owner_id]:
            del self._books[key]

    async def add(self, scope: Scope, names: list[tuple[str, str]], *, kind: str | None = None,
                  value: str | None = None) -> None:
        """给名册加名字（见 ``NameBook.add``）；名册还没建就先建。

        事务回滚时加进来的名字成了多余的：认出来的提及边会指向不存在的实体，读的时候按实体不在跳过；
        有效期一过名册就按已提交的数据重建。
        """
        (await self.get(scope)).add(names, kind=kind, value=value)

    async def get(self, scope: Scope) -> NameBook:
        """取名册：缓存还新就用，否则从已提交的数据重建。"""
        key = (scope.owner_id, compartment_key(scope.compartment))
        cached = self._books.get(key)
        if cached is not None and self._now() - cached[0] < BOOK_TTL_SECONDS:
            self._books.move_to_end(key)
            return cached[1]
        book = await self.build(scope, self._storage().documents)
        self._books[key] = (self._now(), book)
        self._books.move_to_end(key)
        # 过期的与超出上限的（最久未用）都丢掉
        now = self._now()
        for old in [k for k, (at, _) in self._books.items() if now - at >= BOOK_TTL_SECONDS]:
            del self._books[old]
        while len(self._books) > MAX_BOOKS:
            self._books.popitem(last=False)
        return book

    async def build(self, scope: Scope, store: DocumentStore) -> NameBook:
        """从给定的文档存储建一本名册（不进缓存）：没被合并的实体与在用的任职断言。"""
        names: list[tuple[str, str]] = []
        exact: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for e, _ in await self._docs.all_entities(store, scope, where={"merged_into": None},
                                                  order_by="created_at"):
            if e.id == SELF_ID or e.state != "active" or e.label.compartment != scope.compartment:
                continue
            names.extend((n, e.id) for n in (e.name, *e.aliases))
            for key in names_of(e):
                exact[key].append((e.id, e.kind))
        values: list[str] = []
        rows = await self._docs.all_assertions(store, scope, where={
            "predicate": "works_at", "state": "active"})
        for a, _ in rows:
            value = a.current.value
            if a.current.label.compartment == scope.compartment and not value.startswith("ent_"):
                values.append(value)
                if normalize(value) not in exact:
                    names.append((value, name_node_id(scope.compartment, value)))
        return NameBook(names, dict(exact), sorted(set(values)))
