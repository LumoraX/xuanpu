"""记忆文档读写的测试（内存存储）：六个集合的往返、标签、主人隔离、翻页、配额。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from server.contexts.memory.adapters.documents import (
    ASSERTIONS,
    BATCHES,
    ENTITIES,
    NOTES,
    QUOTA,
    QUOTA_ID,
    REVISIONS,
    ImportBatch,
    MemoryDocuments,
    Note,
    Quota,
)
from server.contexts.memory.domain.errors import MemoryLimitReached
from server.contexts.memory.domain.model import AssertionRecord, EntityRecord, Revision
from server.kernel.scope import OWNER_LABEL, Compartment, Label
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import NotFound, VersionConflict
from tests.fakes.scope import scope_for

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
PRIVATE = Label(Compartment.private(), "owner", "private")
PENDING = Label(Compartment.private(), "external")
DOCS = MemoryDocuments()


@dataclass(frozen=True)
class _Limits:
    """测试用的上限。"""

    max_entities: int = 2
    max_assertions: int = 3


def entity(id: str = "ent_1", **kw: Any) -> EntityRecord:  # noqa: A002
    """造一个实体。"""
    args: dict[str, Any] = {
        "id": id, "kind": "person", "name": "老张", "aliases": ("张三",),
        "external_refs": (), "matter_ref": None, "merged_into": None,
        "label": OWNER_LABEL, "created_at": T0}
    args.update(kw)
    return EntityRecord(**args)


def revision(id: str = "rev_1", **kw: Any) -> Revision:  # noqa: A002
    """造一次修订。"""
    args: dict[str, Any] = {
        "id": id, "assertion_id": "asr_1", "subject_id": "ent_1", "predicate": "city",
        "value": "杭州", "provenance": "owner_said", "source_kind": "owner_message",
        "source_ref": None, "confidence": 1.0, "valid_from": None, "valid_to": None,
        "recorded_at": T0, "applies_to": None, "label": PRIVATE}
    args.update(kw)
    return Revision(**args)


def assertion(id: str = "asr_1", rev: Revision | None = None, **kw: Any) -> AssertionRecord:  # noqa: A002
    """造一条断言。"""
    args: dict[str, Any] = {
        "id": id, "state": "active", "current": rev or revision(assertion_id=id),
        "is_preference": False, "undo_ids": (), "batch_id": None, "created_at": T0}
    args.update(kw)
    return AssertionRecord(**args)


async def test_entity_round_trip_label_version_and_isolation() -> None:
    """实体往返相等、文档标签取实体的标签；按版本改写；别的主人按 id 读不到、删不着。"""
    store = MemoryStorage()
    e = entity(label=PRIVATE)
    async with store.unit_of_work(A) as uow:
        assert await DOCS.put_entity(uow, A, e, expected_version=None) == 1
    assert await DOCS.entity(store.documents, A, "ent_1") == (e, 1)
    doc = await store.documents.get(A, ENTITIES, "ent_1")
    assert doc is not None and doc.label == PRIVATE
    renamed = replace(e, name="张老三")
    async with store.unit_of_work(A) as uow:
        assert await DOCS.put_entity(uow, A, renamed, expected_version=1) == 2
    with pytest.raises(VersionConflict):
        async with store.unit_of_work(A) as uow:
            await DOCS.put_entity(uow, A, e, expected_version=1)
    assert await DOCS.entity(store.documents, B, "ent_1") is None
    with pytest.raises(NotFound):
        async with store.unit_of_work(B) as uow:
            await DOCS.delete_entity(uow, B, "ent_1", version=2)
    async with store.unit_of_work(A) as uow:
        await DOCS.delete_entity(uow, A, "ent_1", version=2)
    assert await DOCS.entity(store.documents, A, "ent_1") is None


async def test_entities_query_and_all_pages() -> None:
    """按条件查一页；读全部时翻完所有页。"""
    store, docs = MemoryStorage(), MemoryDocuments(page_size=2)
    async with store.unit_of_work(A) as uow:
        for i in range(5):
            kind = "organization" if i == 4 else "person"
            await docs.put_entity(uow, A, entity(f"ent_{i}", kind=kind), expected_version=None)
    page = await docs.entities(store.documents, A, where={"kind": "person"}, limit=3)
    assert [e.id for e, _ in page.items] == ["ent_0", "ent_1", "ent_2"]
    assert page.next_after is not None
    people = await docs.all_entities(store.documents, A, where={"kind": "person"})
    assert [e.id for e, v in people] == ["ent_0", "ent_1", "ent_2", "ent_3"]
    assert {v for _, v in people} == {1}
    assert await docs.all_entities(store.documents, B) == []


async def test_assertion_and_revision_round_trip() -> None:
    """断言文档标签取当前修订的；修订各自带自己的标签；按断言取修订按时间正序。"""
    store = MemoryStorage()
    old = revision("rev_1", label=PENDING, provenance="pending", source_kind="observation")
    new = revision("rev_2", value="上海", recorded_at=T0 + timedelta(hours=1))
    a = assertion(rev=new, undo_ids=("und_1",), batch_id="imp_1")
    async with store.unit_of_work(A) as uow:
        await DOCS.put_revision(uow, A, new)
        await DOCS.put_revision(uow, A, old)
        await DOCS.put_revision(uow, A, revision("rev_9", assertion_id="asr_9"))
        assert await DOCS.put_assertion(uow, A, a, expected_version=None) == 1
    assert await DOCS.assertion(store.documents, A, "asr_1") == (a, 1)
    doc = await store.documents.get(A, ASSERTIONS, "asr_1")
    assert doc is not None and doc.label == PRIVATE
    rdoc = await store.documents.get(A, REVISIONS, "rev_1")
    assert rdoc is not None and rdoc.label == PENDING
    assert await DOCS.revision(store.documents, A, "rev_1") == old
    assert await DOCS.revisions_of(store.documents, A, "asr_1") == [old, new]
    assert await DOCS.revision(store.documents, B, "rev_1") is None
    assert await DOCS.assertion(store.documents, B, "asr_1") is None
    assert await DOCS.revisions_of(store.documents, B, "asr_1") == []


async def test_assertions_query_and_delete_with_revisions() -> None:
    """按主语查断言；删断言与它的全部修订，别的断言的修订还在。"""
    store, docs = MemoryStorage(), MemoryDocuments(page_size=1)
    async with store.unit_of_work(A) as uow:
        for i in range(3):
            aid = f"asr_{i}"
            rev = revision(f"rev_{i}", assertion_id=aid, subject_id="ent_x" if i else "ent_y")
            await docs.put_revision(uow, A, rev)
            await docs.put_revision(uow, A, revision(f"rev_{i}b", assertion_id=aid))
            await docs.put_assertion(uow, A, assertion(aid, rev), expected_version=None)
    found = await docs.all_assertions(store.documents, A, where={"subject_id": "ent_x"})
    assert [a.id for a, _ in found] == ["asr_1", "asr_2"]
    page = await docs.assertions(store.documents, A, where={"state": "active"}, limit=2)
    assert len(page.items) == 2 and page.next_after is not None
    async with store.unit_of_work(A) as uow:
        deleted = await docs.delete_revisions_of(uow, A, "asr_1")
        await docs.delete_assertion(uow, A, "asr_1", version=1)
    assert sorted(deleted) == ["rev_1", "rev_1b"]
    assert await docs.assertion(store.documents, A, "asr_1") is None
    assert await docs.revisions_of(store.documents, A, "asr_1") == []
    assert len(await docs.revisions_of(store.documents, A, "asr_2")) == 2


async def test_batch_and_note_round_trip_with_caller_label() -> None:
    """导入批与笔记往返相等，标签用调用方给的；别的主人读不到；按版本删。"""
    store = MemoryStorage()
    batch = ImportBatch(id="imp_1", kind="contacts", file_id="fil_1", source_id=None,
                        entity_ids=("ent_1",), assertion_ids=("asr_1", "asr_2"),
                        note_ids=(), created_at=T0, undo_ids=("und_1",))
    note = Note(id="note_1", file_id="fil_2", name="读书笔记.md", index=0,
                text="第一段", batch_id="imp_2", created_at=T0)
    async with store.unit_of_work(A) as uow:
        assert await DOCS.put_batch(uow, A, batch, label=OWNER_LABEL,
                                    expected_version=None) == 1
        await DOCS.put_note(uow, A, note, label=PRIVATE)
    assert await DOCS.batch(store.documents, A, "imp_1") == (batch, 1)
    assert await DOCS.note(store.documents, A, "note_1") == (note, 1)
    ndoc = await store.documents.get(A, NOTES, "note_1")
    bdoc = await store.documents.get(A, BATCHES, "imp_1")
    assert ndoc is not None and ndoc.label == PRIVATE
    assert bdoc is not None and bdoc.label == OWNER_LABEL
    assert await DOCS.batch(store.documents, B, "imp_1") is None
    assert await DOCS.note(store.documents, B, "note_1") is None
    async with store.unit_of_work(A) as uow:
        await DOCS.delete_batch(uow, A, "imp_1", version=1)
        await DOCS.delete_note(uow, A, "note_1", version=1)
    assert await DOCS.batch(store.documents, A, "imp_1") is None
    assert await DOCS.note(store.documents, A, "note_1") is None


async def test_quota_counts_limits_and_owner_label() -> None:
    """配额从零起；加到上限为止，超了抛 ``MemoryLimitReached``；文档带主人标签。"""
    store, limits = MemoryStorage(), _Limits()
    assert await DOCS.quota(store.documents, A) == Quota(entities=0, assertions=0, version=None)
    async with store.unit_of_work(A) as uow:
        got = await DOCS.bump_quota(uow, A, entities=2, assertions=3, limits=limits)
    assert got == Quota(entities=2, assertions=3, version=1)
    doc = await store.documents.get(A, QUOTA, QUOTA_ID)
    assert doc is not None and doc.label == Label(A.compartment, "owner")
    for kw in ({"entities": 1}, {"assertions": 1}):
        with pytest.raises(MemoryLimitReached):
            async with store.unit_of_work(A) as uow:
                await DOCS.bump_quota(uow, A, limits=limits, **kw)
    assert await DOCS.quota(store.documents, B) == Quota(0, 0, None)


async def test_quota_rollback_leaves_counts_unchanged() -> None:
    """事务回滚（包括超限抛出）之后配额不变。"""
    store, limits = MemoryStorage(), _Limits()
    async with store.unit_of_work(A) as uow:
        await DOCS.bump_quota(uow, A, assertions=1, limits=limits)
    with pytest.raises(RuntimeError, match="中途失败"):
        async with store.unit_of_work(A) as uow:
            await DOCS.bump_quota(uow, A, assertions=1, limits=limits)
            raise RuntimeError("中途失败")
    with pytest.raises(MemoryLimitReached):
        async with store.unit_of_work(A) as uow:
            await DOCS.bump_quota(uow, A, assertions=1, limits=limits)
            await DOCS.bump_quota(uow, A, assertions=2, limits=limits)
    assert await DOCS.quota(store.documents, A) == Quota(0, 1, 1)


async def test_quota_decrease_and_negative() -> None:
    """减少不查上限（上限调小后仍能忘掉）；减成负数是记账错了，抛 ``RuntimeError``。"""
    store = MemoryStorage()
    async with store.unit_of_work(A) as uow:
        await DOCS.bump_quota(uow, A, entities=2, limits=_Limits())
    async with store.unit_of_work(A) as uow:
        got = await DOCS.bump_quota(uow, A, entities=-1, limits=_Limits(max_entities=0))
    assert got.entities == 1
    with pytest.raises(RuntimeError):
        async with store.unit_of_work(A) as uow:
            await DOCS.bump_quota(uow, A, entities=-2, limits=_Limits())
    with pytest.raises(RuntimeError):
        async with store.unit_of_work(B) as uow:
            await DOCS.bump_quota(uow, B, assertions=-1, limits=_Limits())
    assert await DOCS.quota(store.documents, A) == Quota(1, 0, 2)
