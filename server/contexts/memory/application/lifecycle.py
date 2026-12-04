"""实体的生命周期：合并重复、拆开（合并的撤回）、忘掉实体（设计稿 5.4）。

每个操作一个事务：实体文档、断言与修订、检索、配额与事件同提交。

- **合并**：被合并者的断言（在用的与已撤回的）逐条加一次新修订、只把主语换成保留者，
  搬了哪些记进被合并者的 ``merge_moves``；保留者新增的别名记进被合并者的 ``merged_aliases``。
  搬断言不发逐条的断言事件，只发一条 ``EntityMerged``：值没变，变的是实体的归属。
- **拆开**：按 ``merge_moves`` 把还在、主语仍是保留者的断言加新修订改回；合并之后又改过的
  也一样搬回（改正不换断言 id，主语也没变）。
- **忘掉**：它的全部断言、合并时搬给别人的它的断言、值指向它的断言（``rel.*``、``works_at``）、被并进它的实体
  （递归，连同它们的断言）一个事务真删；整批忘掉导入时，被并进导入实体的主人自己的实体先拆出来、不删；发每个实体一条 ``EntityForgotten`` 与一条汇总撤回句柄的 ``AssertionForgotten``。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ENTITY, MemoryIndex
from server.contexts.memory.application._assertions import (
    new_revision_id,
    payload,
    with_undo,
)
from server.contexts.memory.application.entities import names_of
from server.contexts.memory.domain.model import SELF_ID
from server.contexts.memory.domain.names import normalize
from server.contexts.memory.events import (
    AssertionForgotten,
    EntityForgotten,
    EntityMerged,
    EntityUnmerged,
)
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.contexts.memory.adapters.documents import Versioned
    from server.contexts.memory.application import Clock, Limits, Provider
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.application.ledger import Ledger
    from server.contexts.memory.application.projection import MapProjection
    from server.contexts.memory.domain.model import AssertionRecord, EntityRecord
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage, UnitOfWork

__all__ = ["EntityLifecycle"]


def _owner(scope: Scope) -> Label:
    """生命周期事件的标签：本隔间、主人自己的（载荷只有 id）。"""
    return Label(scope.compartment, "owner")


def _added_aliases(keep: EntityRecord, merged: EntityRecord) -> tuple[str, ...]:
    """被合并者的名字与别名里，保留者（按规范化比较）还没有的，按出现顺序去重。"""
    have = names_of(keep)
    out: list[str] = []
    for name in (merged.name, *merged.aliases):
        key = normalize(name)
        if key not in have:
            have.add(key)
            out.append(name)
    return tuple(out)


def _without(aliases: Iterable[str], removed: Iterable[str]) -> tuple[str, ...]:
    """从别名里去掉合并时并进来的那些。"""
    gone = set(removed)
    return tuple(a for a in aliases if a not in gone)


class EntityLifecycle:
    """合并、拆开、忘掉实体。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock, limits: Limits,
                 entities: Entities, ledger: Ledger) -> None:
        """注入存储（延迟取）、时钟、上限、实体服务与账本。"""
        self._storage = storage
        self._clock = clock
        self._limits = limits
        self._entities = entities
        self._ledger = ledger
        self._docs = MemoryDocuments()
        self.projection: MapProjection | None = None
        """关系版图的投影钩子（N5）；段关着时为 None。"""

    def _index(self) -> MemoryIndex:
        """当前存储的检索（事务开着时写索引属于这个事务）。"""
        return MemoryIndex(self._storage().index)

    async def _entity(self, store: DocumentStore, scope: Scope,
                      entity_id: str) -> Versioned[EntityRecord]:
        """按 id 读实体本身（不顺着合并走）与版本；本主人名下没有抛 ``NotFoundError``。"""
        found = await self._docs.entity(store, scope, entity_id)
        if found is None:
            raise NotFoundError("实体不存在")
        return found

    async def _move_in(self, uow: UnitOfWork, scope: Scope, rec: AssertionRecord, version: int,
                       subject_id: str) -> None:
        """给断言加一次新修订、只把主语换成 ``subject_id``（状态不变；索引由调用方重建）。"""
        rev = replace(rec.current, id=new_revision_id(), subject_id=subject_id,
                      recorded_at=self._clock())
        await self._docs.put_revision(uow, scope, rev)
        moved = replace(rec, current=rev)
        await self._docs.put_assertion(uow, scope, moved, expected_version=version)
        if self.projection is not None:
            await self.projection.assertion_changed(uow, scope, rec, moved)

    async def _names_changed(self, uow: UnitOfWork, scope: Scope, named: EntityRecord,
                             *entity_ids: str) -> None:
        """合并、拆开之后：新名字补提及边，指向这些实体的边重算。"""
        if self.projection is not None:
            await self.projection.entity_named(uow, scope, named)
            await self.projection.entities_moved(uow, scope, list(entity_ids))

    # ---- 合并 ----

    async def merge(self, scope: Scope, keep_id: str, merge_id: str, *,
                    undo_id: str | None = None) -> EntityRecord:
        """把 ``merge_id`` 并进 ``keep_id``；交回改后的保留者。

        Raises:
            InvalidRequestError: 自己并自己、涉及主人自己、种类不同、任一方已被合并。
            NotFoundError: 任一方在本主人名下不存在。
            VersionConflict: 并发改动（整个事务回滚）。
        """
        if keep_id == merge_id:
            raise InvalidRequestError("不能把实体并进它自己")
        if SELF_ID in (keep_id, merge_id):
            raise InvalidRequestError("主人自己不参与合并")
        async with self._storage().unit_of_work(scope) as uow:
            keep, keep_v = await self._entity(uow.documents, scope, keep_id)
            merged, merged_v = await self._entity(uow.documents, scope, merge_id)
            if keep.kind != merged.kind:
                raise InvalidRequestError("种类不同的实体不能合并")
            if keep.merged_into is not None or merged.merged_into is not None:
                raise InvalidRequestError("已并进别处的实体不能再合并，请用保留的那个")
            # 在用的与已撤回的都搬，拆开时才能各回原样
            moves: list[str] = []
            for rec, version in await self._docs.all_assertions(
                    uow.documents, scope, where={"subject_id": merged.id}, order_by="created_at"):
                await self._move_in(uow, scope, rec, version, keep.id)
                moves.append(rec.id)
            added = _added_aliases(keep, merged)
            keep = replace(keep, aliases=(*keep.aliases, *added),
                           undo_ids=with_undo(keep.undo_ids, undo_id))
            merged = replace(merged, merged_into=keep.id, merge_moves=tuple(moves),
                             merged_aliases=added)
            await self._docs.put_entity(uow, scope, keep, expected_version=keep_v)
            await self._docs.put_entity(uow, scope, merged, expected_version=merged_v)
            await self._index().put_entity(scope, keep)
            await self._index().remove(scope, NS_ENTITY, merged.id)
            await self._entities.reindex_assertions_in(uow, scope, keep)
            await self._names_changed(uow, scope, keep, keep.id, merged.id)
            uow.events.append("memory.EntityMerged", payload(EntityMerged(
                entity_id=keep.id, merged_id=merged.id)), label=_owner(scope))
        return keep

    # ---- 拆开 ----

    async def unmerge(self, scope: Scope, merged_id: str) -> EntityRecord:
        """把 ``merged_id`` 从保留者里拆出来（合并的撤回）；交回拆出来的实体。

        ``merge_moves`` 里已经忘掉的断言跳过，主语已不是保留者的（不会发生，除非记账坏了
        或保留者又被拆过）也跳过，只搬回还挂在保留者身上的。

        Raises:
            NotFoundError: 本主人名下没有这个实体。
            ConflictError: 它没被合并过；或保留者之后又并进了别处（先拆开保留者）。
            VersionConflict: 并发改动（整个事务回滚）。
        """
        async with self._storage().unit_of_work(scope) as uow:
            merged, merged_v = await self._entity(uow.documents, scope, merged_id)
            if merged.merged_into is None:
                raise ConflictError("这个实体没被合并过")
            found = await self._docs.entity(uow.documents, scope, merged.merged_into)
            if found is None:
                raise RuntimeError("被合并实体的保留者不见了：记账坏了")
            keep, keep_v = found
            if keep.merged_into is not None:
                raise ConflictError("保留的那位又并进了别处，先把它拆开")
            await self._move_back_in(uow, scope, merged, keep.id)
            keep = replace(keep, aliases=_without(keep.aliases, merged.merged_aliases))
            merged = replace(merged, merged_into=None, merge_moves=(), merged_aliases=())
            await self._docs.put_entity(uow, scope, keep, expected_version=keep_v)
            await self._docs.put_entity(uow, scope, merged, expected_version=merged_v)
            await self._index().put_entity(scope, keep)
            await self._index().put_entity(scope, merged)
            await self._entities.reindex_assertions_in(uow, scope, merged)
            await self._names_changed(uow, scope, merged, keep.id, merged.id)
            uow.events.append("memory.EntityUnmerged", payload(EntityUnmerged(
                entity_id=keep.id, merged_id=merged.id)), label=_owner(scope))
        return merged

    async def _move_back_in(self, uow: UnitOfWork, scope: Scope, merged: EntityRecord,
                            keep_id: str) -> None:
        """按 ``merge_moves`` 把还在、主语仍是保留者的断言搬回被合并者。

        索引由调用方随后重建被合并者的在用断言时覆盖（同一断言 id，主语名与 fields 换新）。
        """
        for assertion_id in merged.merge_moves:
            found = await self._docs.assertion(uow.documents, scope, assertion_id)
            # 合并后被忘掉的断言不在了，没什么可搬的（不是吞错）
            if found is None or found[0].current.subject_id != keep_id:
                continue
            await self._move_in(uow, scope, found[0], found[1], merged.id)

    # ---- 忘掉 ----

    async def forget_entity(self, scope: Scope, entity_id: str) -> None:
        """真删一个实体，连同它的断言、指向它的关系断言、被并进它的实体。

        被并进别处的实体也可以按 id 忘它本身（不顺着走到保留者）：合并时搬给保留者的它的断言
        一并忘掉，并给保留者的别名一并去掉（那是它的名字）。

        Raises:
            InvalidRequestError: 想忘掉主人自己。
            NotFoundError: 本主人名下没有这个实体。
            VersionConflict: 并发改动（整个事务回滚）。
        """
        if entity_id == SELF_ID:
            raise InvalidRequestError("主人自己不能忘掉")
        async with self._storage().unit_of_work(scope) as uow:
            root, _ = await self._entity(uow.documents, scope, entity_id)
            undo = await self.forget_entities_in(uow, scope, [root], release_foreign=False)
            uow.events.append("memory.AssertionForgotten", payload(AssertionForgotten(
                kind="entity", target_id=root.id, undo_ids=undo)), label=_owner(scope))

    async def forget_entities_in(self, uow: UnitOfWork, scope: Scope,
                                 roots: list[EntityRecord], *,
                                 release_foreign: bool) -> list[str]:
        """在调用方的事务里真删 ``roots`` 与被并进它们的实体及其断言；交回去重后的撤回句柄。

        ``release_foreign``（整批忘掉导入时为真）：被并进来、但不在 ``roots`` 里的实体是主人自己的，
        不删，先拆出来（断言搬回、``merged_into`` 清空）。调用方负责发 ``AssertionForgotten``。
        """
        root_ids = {e.id for e in roots}
        doomed: list[EntityRecord] = []
        for root in roots:
            for e in await self._absorbed(uow.documents, scope, root,
                                          stop=root_ids if release_foreign else None):
                if e.id not in {d.id for d in doomed}:
                    doomed.append(e)
        if release_foreign:
            for e in doomed:
                if e.id not in root_ids:
                    await self._release_in(uow, scope, e)
            doomed = [e for e in doomed if e.id in root_ids]
        undo: list[str] = []
        for rec in await self._doomed_assertions(uow.documents, scope, doomed):
            undo.extend(await self._ledger.forget_in(uow, scope, rec))
        gone = {e.id for e in doomed}
        for e in doomed:
            if e.merged_into is not None and e.merged_into not in gone:
                await self._strip_keeper_in(uow, scope, e)
        for e in doomed:
            undo.extend(await self._delete_entity_in(uow, scope, e.id))
        await self._docs.bump_quota(uow, scope, entities=-len(doomed), limits=self._limits)
        return list(dict.fromkeys(undo))

    async def _release_in(self, uow: UnitOfWork, scope: Scope, e: EntityRecord) -> None:
        """把主人自己的、被并进将删实体的 ``e`` 拆出来：搬回它的断言，清掉合并记账，重建索引。"""
        if e.merged_into is None:
            raise RuntimeError("要拆出来的实体没被合并：记账坏了")
        await self._move_back_in(uow, scope, e, e.merged_into)
        found = await self._docs.entity(uow.documents, scope, e.id)
        if found is None:
            raise RuntimeError("要拆出来的实体不见了：记账坏了")
        freed = replace(found[0], merged_into=None, merge_moves=(), merged_aliases=())
        await self._docs.put_entity(uow, scope, freed, expected_version=found[1])
        await self._index().put_entity(scope, freed)
        await self._entities.reindex_assertions_in(uow, scope, freed)
        await self._names_changed(uow, scope, freed, freed.id, e.merged_into)

    async def _absorbed(self, store: DocumentStore, scope: Scope, root: EntityRecord, *,
                        stop: set[str] | None = None) -> list[EntityRecord]:
        """``root`` 与（递归地）被并进它的全部实体；按发现顺序，根在最前。

        ``stop`` 给了时，不在其中的实体收进来但不再往下找（它下面的跟着它走）。
        """
        out = [root]
        seen = {root.id}
        i = 0
        while i < len(out):
            if stop is not None and i > 0 and out[i].id not in stop:
                i += 1
                continue
            for e, _ in await self._docs.all_entities(store, scope,
                                                      where={"merged_into": out[i].id}):
                if e.id in seen:
                    raise RuntimeError("实体的合并链成环：记账坏了")
                seen.add(e.id)
                out.append(e)
            i += 1
        return out

    async def _doomed_assertions(self, store: DocumentStore, scope: Scope,
                                 doomed: list[EntityRecord]) -> list[AssertionRecord]:
        """要一并忘掉的断言（全部状态）：主语是这些实体的；值等于这些实体 id 的（``rel.*`` 与
        ``works_at`` 这类指向实体的断言，实体 id 是 ``ent_`` 加 ULID，不会与别的值撞上）；
        合并时从这些实体搬给别的实体的（``merge_moves``）。

        指向实体的值在文档 ``current`` 里，不是 body 顶层字段，存储的 ``where`` 查不了，
        谓词前缀也查不了；所以翻一遍本主人的全部断言在这里筛。忘掉实体很少做，翻全表可以接受。
        """
        ids = {e.id for e in doomed}
        moved = {a for e in doomed for a in e.merge_moves}
        out: list[AssertionRecord] = []
        for rec, _ in await self._docs.all_assertions(store, scope):
            cur = rec.current
            if cur.subject_id in ids or rec.id in moved or cur.value in ids:
                out.append(rec)
        return out

    async def _strip_keeper_in(self, uow: UnitOfWork, scope: Scope, root: EntityRecord) -> None:
        """忘掉一个被合并的实体时，从保留者身上去掉它并过去的别名并重建保留者的索引。"""
        if root.merged_into is None:
            return
        keep, keep_v = await self._entity(uow.documents, scope, root.merged_into)
        keep = replace(keep, aliases=_without(keep.aliases, root.merged_aliases))
        await self._docs.put_entity(uow, scope, keep, expected_version=keep_v)
        if keep.merged_into is None:  # 已并进别处的不在实体索引里
            await self._index().put_entity(scope, keep)
        await self._entities.reindex_assertions_in(uow, scope, keep)

    async def _delete_entity_in(self, uow: UnitOfWork, scope: Scope,
                                entity_id: str) -> tuple[str, ...]:
        """删一个实体的文档与索引、发 ``EntityForgotten``；交回它身上的撤回句柄（配额另减）。"""
        e, version = await self._entity(uow.documents, scope, entity_id)
        await self._docs.delete_entity(uow, scope, e.id, version=version)
        await self._index().remove(scope, NS_ENTITY, e.id)
        if self.projection is not None:
            await self.projection.entity_forgotten(uow, scope, e.id)
        uow.events.append("memory.EntityForgotten", payload(EntityForgotten(entity_id=e.id)),
                          label=_owner(scope))
        return e.undo_ids
