"""实体服务：建、改、按 id 取、按名字与别名找、主人自己、解析断言的主语。

每次写开一个事务：实体文档、检索、配额与事件同提交。``*_in`` 版本收调用方的事务，给账本、
导入在自己的事务里用，里面不再开事务（同一上下文不能嵌套事务）。

名字精确匹配读文档（事务里读得到本事务没提交的实体），不靠检索：检索只看已提交的，且两个字的
名字可能被别的命中挤出前几名。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ulid import ULID

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION, NS_ENTITY, MemoryIndex, entity_text
from server.contexts.memory.domain.errors import AmbiguousSubject
from server.contexts.memory.domain.model import (
    ENTITY_KINDS,
    ENTITY_STATES,
    MAX_VALUE,
    SELF_ID,
    EntityKind,
    EntityRecord,
    EntityState,
)
from server.contexts.memory.domain.names import bigram_score, normalize
from server.contexts.memory.events import EntityCreated
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.contexts.memory.api import SubjectRef
    from server.contexts.memory.application import Clock, Limits, Provider
    from server.contexts.memory.application.projection import MapProjection
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage, UnitOfWork

__all__ = ["MAX_MERGE_HOPS", "SELF_NAME", "Entities", "names_of", "new_entity_id"]

SELF_NAME = "我"
"""主人自己那个实体的名字。"""
MAX_MERGE_HOPS = 10
"""顺着 ``merged_into`` 最多走几跳；超了说明合并链坏了（成环或太长）。"""
_SEARCH_FLOOR = 50
"""找实体时检索至少取多少条命中，再按二元组打分重排。"""
_UNSET: object = object()
"""区分「未传参数（保持原样）」与「显式传 None（清空）」。"""


def new_entity_id() -> str:
    """新实体 id：``ent_`` 加 ULID。"""
    return f"ent_{ULID()}"


def _clean_name(name: str) -> str:
    """名字去首尾空白；空的或超长抛 ``InvalidRequestError``。"""
    cleaned = name.strip()
    if not cleaned:
        raise InvalidRequestError("实体的名字不能为空")
    if len(cleaned) > MAX_VALUE:
        raise InvalidRequestError(f"实体的名字最长 {MAX_VALUE} 字")
    return cleaned


def _clean_aliases(aliases: Iterable[str]) -> tuple[str, ...]:
    """别名逐个去首尾空白；空的抛（不悄悄丢掉），重复的只留第一个。"""
    out: list[str] = []
    for alias in aliases:
        cleaned = _clean_name(alias)
        if cleaned not in out:
            out.append(cleaned)
    return tuple(out)


def _check_new(kind: str, matter_ref: str | None, entity_id: str | None, *,
               file_ref: str | None = None) -> None:
    """新建或改类实体的约束：主人自己不能另建；仅事项/文档可带 ``matter_ref``；仅文档可带 ``file_ref``。"""
    if kind not in ENTITY_KINDS:
        raise InvalidRequestError("不认识的实体种类")
    if kind == "self" or entity_id == SELF_ID:
        raise InvalidRequestError("主人自己那个实体由记忆按需建，不能另建")
    if matter_ref is not None and kind not in ("matter", "document"):
        raise InvalidRequestError("只有事项或文档能指向日程里的事项")
    if file_ref is not None and kind != "document":
        raise InvalidRequestError("只有文档能指向资料库里的文件")
    if entity_id is not None and not entity_id.strip():
        raise InvalidRequestError("实体 id 不能为空")


def names_of(e: EntityRecord) -> set[str]:
    """实体规范化后的名字与别名。"""
    return {normalize(e.name), *(normalize(a) for a in e.aliases)}


class Entities:
    """记忆里的实体：人、组织、事项与主人自己。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock, limits: Limits) -> None:
        """注入存储（延迟取）、时钟与上限。"""
        self._storage = storage
        self._clock = clock
        self._limits = limits
        self._docs = MemoryDocuments()
        self.projection: MapProjection | None = None
        """关系版图的投影钩子（N5）；段关着时为 None。"""

    def _index(self) -> MemoryIndex:
        """当前存储的检索（事务开着时写索引属于这个事务）。"""
        return MemoryIndex(self._storage().index)

    # ---- 写 ----

    async def create(self, scope: Scope, *, kind: EntityKind, name: str,
                     aliases: Iterable[str] = (), external_refs: Iterable[str] = (),
                     matter_ref: str | None = None, file_ref: str | None = None,
                     label: Label, entity_id: str | None = None,
                     undo_id: str | None = None) -> EntityRecord:
        """在自己的事务里建一个实体；见 ``create_in``。"""
        async with self._storage().unit_of_work(scope) as uow:
            return await self.create_in(
                uow, scope, kind=kind, name=name, aliases=aliases, external_refs=external_refs,
                matter_ref=matter_ref, file_ref=file_ref, label=label, entity_id=entity_id,
                undo_id=undo_id)

    async def create_in(self, uow: UnitOfWork, scope: Scope, *, kind: EntityKind, name: str,
                        aliases: Iterable[str] = (), external_refs: Iterable[str] = (),
                        matter_ref: str | None = None, file_ref: str | None = None,
                        label: Label, entity_id: str | None = None,
                        undo_id: str | None = None) -> EntityRecord:
        """在调用方的事务里建一个实体：文档、检索、配额加一、``EntityCreated`` 事件。

        Raises:
            InvalidRequestError: 种类不认识或是 ``self``、名字或别名为空、引用字段与种类不配。
            MemoryLimitReached: 实体数到了上限。
            VersionConflict: 指定的 id 已存在。
        """
        _check_new(kind, matter_ref, entity_id, file_ref=file_ref)
        e = EntityRecord(
            id=entity_id if entity_id is not None else new_entity_id(), kind=kind,
            name=_clean_name(name), aliases=_clean_aliases(aliases),
            external_refs=tuple(external_refs), matter_ref=matter_ref, merged_into=None,
            label=label, created_at=self._clock(),
            undo_ids=() if undo_id is None else (undo_id,),
            state="active", file_ref=file_ref)
        await self._insert(uow, scope, e)
        return e

    async def _insert(self, uow: UnitOfWork, scope: Scope, e: EntityRecord) -> None:
        """新实体落库：先查配额（超了整个事务回滚），再写文档、检索与事件。"""
        await self._docs.bump_quota(uow, scope, entities=1, limits=self._limits)
        await self._docs.put_entity(uow, scope, e, expected_version=None)
        await self._index().put_entity(scope, e)
        if self.projection is not None:
            await self.projection.entity_named(uow, scope, e)
        uow.events.append("memory.EntityCreated",
                          EntityCreated(entity_id=e.id, kind=e.kind).model_dump(mode="json"),
                          label=e.label)

    async def update(self, scope: Scope, entity_id: str, *, name: str | None = None,
                     aliases: Iterable[str] | None = None,
                     undo_id: str | None = None) -> EntityRecord:
        """改名字或别名；改名后重建它全部在用断言的索引（主语名变了）。

        Raises:
            NotFoundError: 本主人名下没有这个实体。
            ConflictError: 实体已并进别的实体。
            InvalidRequestError: 名字或别名为空。
        """
        async with self._storage().unit_of_work(scope) as uow:
            found = await self._docs.entity(uow.documents, scope, entity_id)
            if found is None:
                raise NotFoundError("实体不存在")
            old, version = found
            if old.merged_into is not None:
                raise ConflictError("实体已并进别的实体，请改保留的那个")
            new = replace(
                old, name=old.name if name is None else _clean_name(name),
                aliases=old.aliases if aliases is None else _clean_aliases(aliases),
                undo_ids=old.undo_ids if undo_id is None else (*old.undo_ids, undo_id))
            await self._docs.put_entity(uow, scope, new, expected_version=version)
            if new.state == "active":
                await self._index().put_entity(scope, new)
                if new.name != old.name:
                    await self.reindex_assertions_in(uow, scope, new)
                if self.projection is not None and (new.name, new.aliases) != (old.name, old.aliases):
                    await self.projection.entity_named(uow, scope, new)
                    await self.projection.entities_moved(uow, scope, [new.id])
            return new

    async def reclassify(self, scope: Scope, entity_id: str, *, kind: EntityKind,
                         name: str | None = None, matter_ref: str | None | object = _UNSET,
                         file_ref: str | None | object = _UNSET,
                         undo_id: str | None = None) -> EntityRecord:
        """调整实体种类、可选改名并同步事项/文件引用（不改 id，保留原有断言）。"""
        async with self._storage().unit_of_work(scope) as uow:
            old, version = await self._load_mutable(uow, scope, entity_id)
            if old.kind == "self" or old.id == SELF_ID or kind == "self":
                raise InvalidRequestError("不能修改主人自己这个实体的种类")
            next_matter = (
                old.matter_ref if kind in ("matter", "document") else None
            ) if matter_ref is _UNSET else matter_ref
            next_file = (
                old.file_ref if kind == "document" else None
            ) if file_ref is _UNSET else file_ref
            assert next_matter is None or isinstance(next_matter, str)
            assert next_file is None or isinstance(next_file, str)
            _check_new(kind, next_matter, None, file_ref=next_file)
            new = replace(
                old, kind=kind, name=old.name if name is None else _clean_name(name),
                matter_ref=next_matter, file_ref=next_file,
                undo_ids=old.undo_ids if undo_id is None else (*old.undo_ids, undo_id),
            )
            await self._docs.put_entity(uow, scope, new, expected_version=version)
            await self._sync_after_change(uow, scope, old, new)
            return new

    async def set_state(self, scope: Scope, entity_id: str, state: EntityState, *,
                        undo_id: str | None = None) -> EntityRecord:
        """切换实体的生命周期状态（``active`` / ``inactive``）；停用后移出默认检索。"""
        if state not in ENTITY_STATES:
            raise InvalidRequestError("不认识的实体状态")
        async with self._storage().unit_of_work(scope) as uow:
            old, version = await self._load_mutable(uow, scope, entity_id)
            if old.kind == "self" or old.id == SELF_ID:
                raise InvalidRequestError("不能停用主人自己这个实体")
            new = replace(
                old, state=state,
                undo_ids=old.undo_ids if undo_id is None else (*old.undo_ids, undo_id),
            )
            await self._docs.put_entity(uow, scope, new, expected_version=version)
            await self._sync_after_change(uow, scope, old, new)
            return new

    async def restore(self, scope: Scope, entity_id: str, *, name: str,
                      aliases: Iterable[str], kind: EntityKind | None = None,
                      matter_ref: str | None | object = _UNSET,
                      file_ref: str | None | object = _UNSET,
                      state: EntityState | None = None) -> EntityRecord:
        """撤回专用：把实体的名字、别名、种类、引用与状态一并还原。"""
        async with self._storage().unit_of_work(scope) as uow:
            old, version = await self._load_mutable(uow, scope, entity_id)
            next_kind = old.kind if kind is None else kind
            next_matter = old.matter_ref if matter_ref is _UNSET else matter_ref
            next_file = old.file_ref if file_ref is _UNSET else file_ref
            next_state = old.state if state is None else state
            assert next_matter is None or isinstance(next_matter, str)
            assert next_file is None or isinstance(next_file, str)
            if next_kind != "self":
                _check_new(next_kind, next_matter, None, file_ref=next_file)
            new = replace(
                old, kind=next_kind, name=_clean_name(name), aliases=_clean_aliases(aliases),
                matter_ref=next_matter, file_ref=next_file, state=next_state,
            )
            await self._docs.put_entity(uow, scope, new, expected_version=version)
            await self._sync_after_change(uow, scope, old, new)
            return new

    async def _load_mutable(self, uow: UnitOfWork, scope: Scope,
                            entity_id: str) -> tuple[EntityRecord, int]:
        """读一个尚未合并的实体及版本。"""
        found = await self._docs.entity(uow.documents, scope, entity_id)
        if found is None:
            raise NotFoundError("实体不存在")
        old, version = found
        if old.merged_into is not None:
            raise ConflictError("实体已并进别的实体，请改保留的那个")
        return old, version

    async def _sync_after_change(self, uow: UnitOfWork, scope: Scope, old: EntityRecord,
                                 new: EntityRecord) -> None:
        """按新旧状态与名称同步实体索引、断言索引与关系名册。"""
        index = self._index()
        if new.state == "inactive":
            await index.remove(scope, NS_ENTITY, new.id)
            for a, _ in await self._docs.all_assertions(
                    uow.documents, scope, where={"subject_id": new.id, "state": "active"}):
                await index.remove(scope, NS_ASSERTION, a.id)
            if self.projection is not None:
                self.projection.books.invalidate(scope)
            return
        await index.put_entity(scope, new)
        if old.state == "inactive" or new.name != old.name:
            await self.reindex_assertions_in(uow, scope, new)
        if self.projection is not None:
            self.projection.books.invalidate(scope)
            if old.state == "inactive" or (new.name, new.aliases, new.kind) != (
                old.name, old.aliases, old.kind
            ):
                await self.projection.entity_named(uow, scope, new)
                await self.projection.entities_moved(uow, scope, [new.id])

    async def reindex_assertions_in(self, uow: UnitOfWork, scope: Scope,
                                    e: EntityRecord) -> None:
        """重建以 ``e`` 为主语的全部在用断言的索引（正文里带主语名）。"""
        index = self._index()
        for a, _ in await self._docs.all_assertions(
                uow.documents, scope, where={"subject_id": e.id, "state": "active"}):
            await index.put_assertion(scope, a, e.name)
            # 主语名进了向量的正文：改名、合并、拆开后这些断言的向量要重算
            if self.projection is not None and self.projection.vectors is not None:
                await self.projection.vectors.assertion_changed(uow, scope, a, a)

    # ---- 读 ----

    async def lookup(self, store: DocumentStore, scope: Scope, entity_id: str, *,
                     follow: bool = True) -> EntityRecord | None:
        """从给定的文档存储读一个实体；``follow`` 时顺着 ``merged_into`` 走到保留者。

        Raises:
            RuntimeError: 合并链超过 ``MAX_MERGE_HOPS`` 跳（成环或记账坏了）。
        """
        found = await self._docs.entity(store, scope, entity_id)
        hops = 0
        while found is not None and follow and found[0].merged_into is not None:
            hops += 1
            if hops > MAX_MERGE_HOPS:
                raise RuntimeError("实体的合并链太长或成环")
            found = await self._docs.entity(store, scope, found[0].merged_into)
        return None if found is None else found[0]

    async def get(self, scope: Scope, entity_id: str, *,
                  follow: bool = True) -> EntityRecord | None:
        """按 id 取实体（事务外读已提交的）；没有或是别的主人的返回 None。"""
        return await self.lookup(self._storage().documents, scope, entity_id, follow=follow)

    async def require(self, scope: Scope, entity_id: str) -> EntityRecord:
        """按 id 取实体（顺着合并走）；没有抛 ``NotFoundError``。"""
        e = await self.get(scope, entity_id)
        if e is None:
            raise NotFoundError("实体不存在")
        return e

    async def exact(self, store: DocumentStore, scope: Scope, name: str, *,
                    kind: str | None = None,
                    include_inactive: bool = False) -> list[EntityRecord]:
        """规范化后名字或别名与 ``name`` 相同、没被合并的实体，按建立时间正序。"""
        key = normalize(name)
        where: dict[str, object] = {"merged_into": None}
        if kind is not None:
            where["kind"] = kind
        rows = await self._docs.all_entities(store, scope, where=where, order_by="created_at")
        return [
            e for e, _ in rows
            if (include_inactive or e.state == "active") and key in names_of(e)
        ]

    async def by_name(self, scope: Scope, name: str, *,
                      include_inactive: bool = False) -> list[EntityRecord]:
        """事务外按名字或别名精确找（全部种类、没被合并的），按建立时间正序。"""
        return await self.exact(self._storage().documents, scope, name,
                                include_inactive=include_inactive)

    async def find(self, scope: Scope, *, kind: str | None = None, q: str | None = None,
                   limit: int = 20, include_inactive: bool = False) -> list[EntityRecord]:
        """按种类与名字找实体，不含已合并的；默认只返回 ``active`` 实体。

        ``q``：规范化名字与别名精确匹配的在前；再是检索 ``memory.entity`` 的命中，按中文二元组
        打分降序。没有 ``q`` 时按建立时间正序。

        Raises:
            InvalidRequestError: ``limit`` 小于 1，或 ``q`` 是空白。
        """
        if limit < 1:
            raise InvalidRequestError("limit 至少为 1")
        store = self._storage().documents
        if q is None:
            where: dict[str, object] = {"merged_into": None}
            if kind is not None:
                where["kind"] = kind
            rows = await self._docs.all_entities(store, scope, where=where, order_by="created_at")
            items = [e for e, _ in rows if include_inactive or e.state == "active"]
            return items[:limit]
        key = normalize(q)
        if not key:
            raise InvalidRequestError("检索词不能为空")
        exact = await self.exact(store, scope, q, kind=kind, include_inactive=include_inactive)
        seen = {e.id for e in exact}
        others: list[EntityRecord] = []
        for hit in await self._index().search(scope, NS_ENTITY, key,
                                              limit=max(limit * 4, _SEARCH_FLOOR)):
            found = await self._docs.entity(store, scope, hit.id)
            # 索引是派生数据：文档刚被删掉时命中可能还在，跳过即可（不是吞错）
            if found is None or hit.id in seen:
                continue
            e = found[0]
            if e.merged_into is None and (include_inactive or e.state == "active") \
                    and (kind is None or e.kind == kind):
                seen.add(e.id)
                others.append(e)
        if include_inactive:
            where = {"merged_into": None}
            if kind is not None:
                where["kind"] = kind
            for e, _ in await self._docs.all_entities(store, scope, where=where):
                if e.state == "inactive" and e.id not in seen and key in normalize(entity_text(e)):
                    seen.add(e.id)
                    others.append(e)
        others.sort(key=lambda e: (-bigram_score(key, entity_text(e)), e.id))
        return [*exact, *others][:limit]

    # ---- 主人自己与主语 ----

    async def self_entity_in(self, uow: UnitOfWork, scope: Scope) -> EntityRecord:
        """主人自己那个实体；没有就在调用方的事务里建（id 固定、名「我」、主人标签）。"""
        found = await self._docs.entity(uow.documents, scope, SELF_ID)
        if found is not None:
            return found[0]
        me = EntityRecord(
            id=SELF_ID, kind="self", name=SELF_NAME, aliases=(), external_refs=(),
            matter_ref=None, merged_into=None, label=Label(scope.compartment, "owner"),
            created_at=self._clock())
        await self._insert(uow, scope, me)
        return me

    async def lookup_subject(self, store: DocumentStore, scope: Scope,
                             subject: str | SubjectRef) -> EntityRecord | None:
        """只读地解析主语：实体 id（``"self"`` 也认作主人自己）或引用；找不到返回 None。

        Raises:
            AmbiguousSubject: 引用按种类与名字匹配到不止一个实体。
        """
        if isinstance(subject, str):
            return await self.lookup(store, scope, SELF_ID if subject == "self" else subject)
        if subject.kind == "self":
            return await self.lookup(store, scope, SELF_ID)
        matches = await self.exact(store, scope, subject.name, kind=subject.kind)
        if len(matches) > 1:
            raise AmbiguousSubject("同名的实体不止一个，请给实体 id")
        return matches[0] if matches else None

    async def resolve_in(self, uow: UnitOfWork, scope: Scope, subject: str | SubjectRef, *,
                         create: bool, label: Label | None = None) -> EntityRecord | None:
        """在调用方的事务里解析断言的主语。

        实体 id 找不到抛 ``NotFoundError``（id 不能凭空建）；主人自己与按名字的引用找不到时，
        ``create`` 为真就新建（引用新建的实体用 ``label``），否则返回 None。

        Raises:
            NotFoundError: 给的实体 id 在本主人名下不存在。
            AmbiguousSubject: 引用匹配到不止一个实体。
            ValueError: 要按引用新建却没给标签（调用方的 bug）。
        """
        found = await self.lookup_subject(uow.documents, scope, subject)
        if found is not None:
            return found
        if isinstance(subject, str):
            if subject not in ("self", SELF_ID):
                raise NotFoundError("主语实体不存在")
            return await self.self_entity_in(uow, scope) if create else None
        if not create:
            return None
        if subject.kind == "self":
            return await self.self_entity_in(uow, scope)
        if label is None:
            raise ValueError("按引用新建主语要给标签")
        return await self.create_in(uow, scope, kind=subject.kind, name=subject.name,
                                    label=label)
