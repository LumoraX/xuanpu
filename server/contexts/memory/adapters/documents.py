"""记忆文档的读写：实体、断言、修订、导入批、笔记、配额六个集合。

写只经调用方给的事务（``UnitOfWork``），读收任一 ``DocumentStore``（事务里的 ``uow.documents``
读得到本事务没提交的写；事务外用 ``storage.documents``）。读交回领域对象与文档版本号，改写与
删除都带版本号，冲突原样抛 ``VersionConflict``。

文档标签：实体文档用实体的标签，断言与修订文档用修订的标签；导入批、笔记由调用方给标签；
配额文档用本隔间的主人标签。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast, get_args

from server.contexts.memory.domain.errors import MemoryLimitReached
from server.contexts.memory.domain.model import (
    AssertionRecord,
    EntityRecord,
    Revision,
    assertion_body,
    assertion_from,
    entity_body,
    entity_from,
    revision_body,
    revision_from,
    stamp,
    unstamp,
)
from server.kernel.scope import Label
from server.kernel.storage.ports import Page

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore, UnitOfWork

__all__ = [
    "ASSERTIONS", "BATCHES", "ENTITIES", "NOTES", "QUOTA", "QUOTA_ID", "REVISIONS",
    "ImportBatch", "ImportKind", "MemoryDocuments", "Note", "Quota", "QuotaLimits", "Versioned",
]

ENTITIES = "memory.entity"
ASSERTIONS = "memory.assertion"
REVISIONS = "memory.assertion_revision"
BATCHES = "memory.import_batch"
NOTES = "memory.note"
QUOTA = "memory.quota"
QUOTA_ID = "totals"
"""每位主人一条配额文档的 id。"""

ImportKind = Literal["contacts", "notes"]
IMPORT_KINDS: tuple[str, ...] = get_args(ImportKind)

type Versioned[T] = tuple[T, int]
"""领域对象与它所在文档的版本号。"""


@dataclass(frozen=True)
class ImportBatch:
    """一批导入（文档 ``memory.import_batch``）：建了哪些实体、断言、笔记，整批忘掉时据此删。"""

    id: str
    kind: ImportKind
    file_id: str | None
    source_id: str | None
    entity_ids: tuple[str, ...]
    assertion_ids: tuple[str, ...]
    note_ids: tuple[str, ...]
    created_at: datetime
    undo_ids: tuple[str, ...]

    def to_body(self) -> dict[str, Any]:
        """转文档 body（不含 id）。"""
        return {
            "kind": self.kind, "file_id": self.file_id, "source_id": self.source_id,
            "entity_ids": list(self.entity_ids), "assertion_ids": list(self.assertion_ids),
            "note_ids": list(self.note_ids), "created_at": stamp(self.created_at),
            "undo_ids": list(self.undo_ids),
        }

    @classmethod
    def from_body(cls, id: str, body: dict[str, Any]) -> ImportBatch:  # noqa: A002
        """从文档读回；缺字段抛 ``KeyError``，种类不认识抛 ``ValueError``。"""
        kind = body["kind"]
        if kind not in IMPORT_KINDS:
            raise ValueError("存着的导入种类不认识")
        return cls(
            id=id, kind=cast("ImportKind", kind), file_id=body["file_id"],
            source_id=body["source_id"], entity_ids=tuple(body["entity_ids"]),
            assertion_ids=tuple(body["assertion_ids"]), note_ids=tuple(body["note_ids"]),
            created_at=unstamp(body["created_at"]), undo_ids=tuple(body["undo_ids"]),
        )


@dataclass(frozen=True)
class Note:
    """主人导入的笔记的一块（文档 ``memory.note``）：不是断言，只供检索。"""

    id: str
    file_id: str
    name: str
    index: int
    text: str
    batch_id: str
    created_at: datetime

    def to_body(self) -> dict[str, Any]:
        """转文档 body（不含 id）。"""
        return {
            "file_id": self.file_id, "name": self.name, "index": self.index, "text": self.text,
            "batch_id": self.batch_id, "created_at": stamp(self.created_at),
        }

    @classmethod
    def from_body(cls, id: str, body: dict[str, Any]) -> Note:  # noqa: A002
        """从文档读回；缺字段抛 ``KeyError``。"""
        return cls(
            id=id, file_id=body["file_id"], name=body["name"], index=int(body["index"]),
            text=body["text"], batch_id=body["batch_id"],
            created_at=unstamp(body["created_at"]),
        )


@dataclass(frozen=True)
class Quota:
    """一位主人的实体数与断言数；``version`` 为 None 表示还没有配额文档（都是 0）。"""

    entities: int
    assertions: int
    version: int | None


class QuotaLimits(Protocol):
    """配额上限：应用层的 ``Limits`` 数据类满足它（两个只读属性）。"""

    @property
    def max_entities(self) -> int:
        """每位主人最多多少实体。"""
        ...

    @property
    def max_assertions(self) -> int:
        """每位主人最多多少断言。"""
        ...


def owner_label(scope: Scope) -> Label:
    """配额文档的标签：本隔间、主人自己的。"""
    return Label(scope.compartment, "owner")


class MemoryDocuments:
    """记忆六个集合的读写；``page_size`` 是读全部时每页取多少条。"""

    def __init__(self, *, page_size: int = 200) -> None:
        """记下翻页大小。"""
        self._page = page_size

    async def _all(self, store: DocumentStore, scope: Scope, collection: str, *,
                   where: Mapping[str, Any] | None, order_by: str | None) -> list[Document]:
        """按条件查，循环 ``Page.next_after`` 翻完所有页。"""
        out: list[Document] = []
        after: str | None = None
        while True:
            page = await store.query(scope, collection, where=where, order_by=order_by,
                                     limit=self._page, after=after)
            out.extend(page.items)
            if page.next_after is None:
                return out
            after = page.next_after

    # ---- 实体 ----

    async def entity(self, store: DocumentStore, scope: Scope,
                     entity_id: str) -> Versioned[EntityRecord] | None:
        """读一个实体与版本；没有（或是别的主人的）返回 None。"""
        doc = await store.get(scope, ENTITIES, entity_id)
        return None if doc is None else (entity_from(doc.id, doc.body, doc.label), doc.version)

    async def put_entity(self, uow: UnitOfWork, scope: Scope, e: EntityRecord, *,
                         expected_version: int | None) -> int:
        """新建（``expected_version=None``）或按版本改写一个实体；交回新版本号。"""
        doc = await uow.documents.put(scope, ENTITIES, e.id, entity_body(e), label=e.label,
                                      expected_version=expected_version)
        return doc.version

    async def delete_entity(self, uow: UnitOfWork, scope: Scope, entity_id: str, *,
                            version: int) -> None:
        """按版本真删一个实体。"""
        await uow.documents.delete(scope, ENTITIES, entity_id, expected_version=version)

    async def entities(self, store: DocumentStore, scope: Scope, *,
                       where: Mapping[str, Any] | None = None, order_by: str | None = None,
                       limit: int = 100,
                       after: str | None = None) -> Page[Versioned[EntityRecord]]:
        """按条件查一页实体。"""
        page = await store.query(scope, ENTITIES, where=where, order_by=order_by,
                                 limit=limit, after=after)
        return Page([(entity_from(d.id, d.body, d.label), d.version) for d in page.items],
                    page.next_after)

    async def all_entities(self, store: DocumentStore, scope: Scope, *,
                           where: Mapping[str, Any] | None = None,
                           order_by: str | None = None) -> list[Versioned[EntityRecord]]:
        """按条件查出全部实体（翻完所有页）。"""
        docs = await self._all(store, scope, ENTITIES, where=where, order_by=order_by)
        return [(entity_from(d.id, d.body, d.label), d.version) for d in docs]

    # ---- 断言 ----

    async def assertion(self, store: DocumentStore, scope: Scope,
                        assertion_id: str) -> Versioned[AssertionRecord] | None:
        """读一条断言与版本；没有返回 None。"""
        doc = await store.get(scope, ASSERTIONS, assertion_id)
        return None if doc is None else (assertion_from(doc.id, doc.body, doc.label),
                                         doc.version)

    async def put_assertion(self, uow: UnitOfWork, scope: Scope, a: AssertionRecord, *,
                            expected_version: int | None) -> int:
        """新建或按版本改写一条断言（标签取当前修订的）；交回新版本号。"""
        doc = await uow.documents.put(scope, ASSERTIONS, a.id, assertion_body(a),
                                      label=a.current.label,
                                      expected_version=expected_version)
        return doc.version

    async def delete_assertion(self, uow: UnitOfWork, scope: Scope, assertion_id: str, *,
                               version: int) -> None:
        """按版本真删一条断言（修订另删，见 ``delete_revisions_of``）。"""
        await uow.documents.delete(scope, ASSERTIONS, assertion_id, expected_version=version)

    async def assertions(self, store: DocumentStore, scope: Scope, *,
                         where: Mapping[str, Any] | None = None, order_by: str | None = None,
                         limit: int = 100,
                         after: str | None = None) -> Page[Versioned[AssertionRecord]]:
        """按条件查一页断言（``where`` 用断言 body 的顶层字段）。"""
        page = await store.query(scope, ASSERTIONS, where=where, order_by=order_by,
                                 limit=limit, after=after)
        return Page([(assertion_from(d.id, d.body, d.label), d.version) for d in page.items],
                    page.next_after)

    async def all_assertions(self, store: DocumentStore, scope: Scope, *,
                             where: Mapping[str, Any] | None = None,
                             order_by: str | None = None) -> list[Versioned[AssertionRecord]]:
        """按条件查出全部断言（翻完所有页）。"""
        docs = await self._all(store, scope, ASSERTIONS, where=where, order_by=order_by)
        return [(assertion_from(d.id, d.body, d.label), d.version) for d in docs]

    # ---- 修订（只新建，不改写） ----

    async def revision(self, store: DocumentStore, scope: Scope,
                       revision_id: str) -> Revision | None:
        """读一次修订；没有返回 None。修订只新建、不改写，所以不交版本号。"""
        doc = await store.get(scope, REVISIONS, revision_id)
        return None if doc is None else revision_from(doc.id, doc.body, doc.label)

    async def put_revision(self, uow: UnitOfWork, scope: Scope, r: Revision) -> None:
        """新建一次修订（标签取修订自己的）；同 id 已存在抛 ``VersionConflict``。"""
        await uow.documents.put(scope, REVISIONS, r.id, revision_body(r), label=r.label,
                                expected_version=None)

    async def revisions_of(self, store: DocumentStore, scope: Scope,
                           assertion_id: str) -> list[Revision]:
        """一条断言的全部修订，按记录时间正序（同时间按修订 id）。"""
        docs = await self._all(store, scope, REVISIONS, where={"assertion_id": assertion_id},
                               order_by="recorded_at")
        return [revision_from(d.id, d.body, d.label) for d in docs]

    async def delete_revisions_of(self, uow: UnitOfWork, scope: Scope,
                                  assertion_id: str) -> list[str]:
        """真删一条断言的全部修订；交回删掉的修订 id。"""
        docs = await self._all(uow.documents, scope, REVISIONS,
                               where={"assertion_id": assertion_id}, order_by=None)
        for d in docs:
            await uow.documents.delete(scope, REVISIONS, d.id, expected_version=d.version)
        return [d.id for d in docs]

    # ---- 导入批 ----

    async def batch(self, store: DocumentStore, scope: Scope,
                    batch_id: str) -> Versioned[ImportBatch] | None:
        """读一批导入与版本；没有返回 None。"""
        doc = await store.get(scope, BATCHES, batch_id)
        return None if doc is None else (ImportBatch.from_body(doc.id, doc.body), doc.version)

    async def put_batch(self, uow: UnitOfWork, scope: Scope, b: ImportBatch, *, label: Label,
                        expected_version: int | None) -> int:
        """新建或按版本改写一批导入（标签由调用方给）；交回新版本号。"""
        doc = await uow.documents.put(scope, BATCHES, b.id, b.to_body(), label=label,
                                      expected_version=expected_version)
        return doc.version

    async def delete_batch(self, uow: UnitOfWork, scope: Scope, batch_id: str, *,
                           version: int) -> None:
        """按版本真删一批导入的记录。"""
        await uow.documents.delete(scope, BATCHES, batch_id, expected_version=version)

    # ---- 笔记 ----

    async def note(self, store: DocumentStore, scope: Scope,
                   note_id: str) -> Versioned[Note] | None:
        """读一块笔记与版本；没有返回 None。"""
        doc = await store.get(scope, NOTES, note_id)
        return None if doc is None else (Note.from_body(doc.id, doc.body), doc.version)

    async def put_note(self, uow: UnitOfWork, scope: Scope, n: Note, *, label: Label) -> None:
        """新建一块笔记（标签由调用方给）；同 id 已存在抛 ``VersionConflict``。"""
        await uow.documents.put(scope, NOTES, n.id, n.to_body(), label=label,
                                expected_version=None)

    async def delete_note(self, uow: UnitOfWork, scope: Scope, note_id: str, *,
                          version: int) -> None:
        """按版本真删一块笔记。"""
        await uow.documents.delete(scope, NOTES, note_id, expected_version=version)

    # ---- 配额 ----

    async def all_batches(self, store: DocumentStore, scope: Scope) -> list[ImportBatch]:
        """本主人的全部导入批，按建立时间正序（导出用）。"""
        docs = await self._all(store, scope, BATCHES, where=None, order_by="created_at")
        return [ImportBatch.from_body(d.id, d.body) for d in docs]

    async def all_notes(self, store: DocumentStore, scope: Scope) -> list[Note]:
        """本主人的全部笔记块，按建立时间正序（导出用）。"""
        docs = await self._all(store, scope, NOTES, where=None, order_by="created_at")
        return [Note.from_body(d.id, d.body) for d in docs]

    async def quota(self, store: DocumentStore, scope: Scope) -> Quota:
        """读本主人的实体数与断言数；还没有配额文档时都是 0、版本 None。"""
        doc = await store.get(scope, QUOTA, QUOTA_ID)
        if doc is None:
            return Quota(entities=0, assertions=0, version=None)
        return Quota(entities=int(doc.body["entities"]), assertions=int(doc.body["assertions"]),
                     version=doc.version)

    async def bump_quota(self, uow: UnitOfWork, scope: Scope, *, entities: int = 0,
                         assertions: int = 0, limits: QuotaLimits) -> Quota:
        """在事务里读改配额：加了之后超上限抛 ``MemoryLimitReached``，减成负数抛 ``RuntimeError``。

        只有增加的那一项查上限（上限调小之后照样能忘掉）；两项都不变时不写。交回改后的配额。
        """
        cur = await self.quota(uow.documents, scope)
        new_e, new_a = cur.entities + entities, cur.assertions + assertions
        if new_e < 0 or new_a < 0:
            # 计数与文档对不上：是记账的 bug，不能悄悄截成 0
            raise RuntimeError("记忆配额减成了负数：计数与文档对不上")
        if entities > 0 and new_e > limits.max_entities:
            raise MemoryLimitReached(f"实体数到了上限（{limits.max_entities}）")
        if assertions > 0 and new_a > limits.max_assertions:
            raise MemoryLimitReached(f"断言数到了上限（{limits.max_assertions}）")
        if entities == 0 and assertions == 0:
            return cur
        doc = await uow.documents.put(
            scope, QUOTA, QUOTA_ID, {"entities": new_e, "assertions": new_a},
            label=owner_label(scope), expected_version=cur.version)
        return Quota(entities=new_e, assertions=new_a, version=doc.version)
