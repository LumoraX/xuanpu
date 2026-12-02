"""记忆检索适配的测试：三个命名空间、正文规则、事务里写索引、两个字的中文名（内存与 SQLite）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.memory.adapters.index import (
    NS_ASSERTION,
    NS_ENTITY,
    NS_NOTE,
    MemoryIndex,
    assertion_text,
)
from server.contexts.memory.domain.model import AssertionRecord, EntityRecord, Revision
from server.kernel.scope import OWNER_LABEL, Compartment, Label
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

    from server.kernel.storage.ports import Storage

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
EXTERNAL = Label(Compartment.private(), "external")


def entity(**kw: Any) -> EntityRecord:
    """造一个实体：名字两个字，带一个别名。"""
    args: dict[str, Any] = {
        "id": "ent_1", "kind": "person", "name": "老张", "aliases": ("张建国",),
        "external_refs": (), "matter_ref": None, "merged_into": None,
        "label": OWNER_LABEL, "created_at": T0}
    args.update(kw)
    return EntityRecord(**args)


def assertion(**kw: Any) -> AssertionRecord:
    """造一条断言；``kw`` 改当前修订的字段。"""
    rev: dict[str, Any] = {
        "id": "rev_1", "assertion_id": "asr_1", "subject_id": "ent_1", "predicate": "city",
        "value": "杭州西湖边", "provenance": "owner_said", "source_kind": "owner_message",
        "source_ref": None, "confidence": 1.0, "valid_from": None, "valid_to": None,
        "recorded_at": T0, "applies_to": None, "label": OWNER_LABEL}
    rev.update(kw)
    return AssertionRecord(id="asr_1", state="active", current=Revision(**rev),
                           is_preference=False, undo_ids=(), batch_id=None, created_at=T0)


def test_assertion_text_rules() -> None:
    """在用的主人说的：主语名、谓词中文名、值；pending 与外部标签的只放值。"""
    assert assertion_text(assertion(), "老张") == "老张 城市 杭州西湖边"
    assert assertion_text(assertion(predicate="rel.friend"), "老张") == "老张 关系 friend 杭州西湖边"
    pending = assertion(provenance="pending", source_kind="observation")
    assert assertion_text(pending, "老张") == "杭州西湖边"
    external = replace(pending, current=replace(pending.current, label=EXTERNAL))
    assert assertion_text(external, "老张") == "杭州西湖边"
    inferred_external = assertion(provenance="inferred", label=EXTERNAL)
    assert assertion_text(inferred_external, "老张") == "杭州西湖边"


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_two_char_name_found_in_entities_and_assertions(
        backend: str, tmp_path: Path) -> None:
    """两个字的中文名经内存与 SQLite 都搜得到；fields 只放 id，不放值。"""
    storage = await _open(backend, tmp_path)
    try:
        idx = MemoryIndex(storage.index)
        async with storage.unit_of_work(A):
            await idx.put_entity(A, entity())
            await idx.put_assertion(A, assertion(), "老张")
        hits = await idx.search(A, NS_ENTITY, "老张", limit=5)
        assert [h.id for h in hits] == ["ent_1"]
        assert [h.id for h in await idx.search(A, NS_ENTITY, "张建国", limit=5)] == ["ent_1"]
        found = await idx.search(A, NS_ASSERTION, "老张", limit=5)
        assert [h.id for h in found] == ["asr_1"]
        assert found[0].fields == {"subject_id": "ent_1"}
        assert await idx.search(B, NS_ENTITY, "老张", limit=5) == []
    finally:
        await _close(storage)


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_pending_text_lacks_subject_name(backend: str, tmp_path: Path) -> None:
    """待核实的断言只索引值：按主语名搜不到，按值搜得到。"""
    storage = await _open(backend, tmp_path)
    try:
        idx = MemoryIndex(storage.index)
        await idx.put_assertion(A, assertion(provenance="pending"), "老张")
        assert await idx.search(A, NS_ASSERTION, "老张", limit=5) == []
        assert [h.id for h in await idx.search(A, NS_ASSERTION, "西湖", limit=5)] == ["asr_1"]
    finally:
        await _close(storage)


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
async def test_index_writes_belong_to_transaction(backend: str, tmp_path: Path) -> None:
    """事务里写的索引随事务：回滚就作废，提交才可见。"""
    storage = await _open(backend, tmp_path)
    try:
        idx = MemoryIndex(storage.index)
        with pytest.raises(RuntimeError, match="回滚"):
            async with storage.unit_of_work(A):
                await idx.put_entity(A, entity())
                raise RuntimeError("回滚")
        assert await idx.search(A, NS_ENTITY, "老张", limit=5) == []
        async with storage.unit_of_work(A):
            await idx.put_note(A, "note_1", "周三下午和老王喝茶", {"file_id": "fil_1"})
        hits = await idx.search(A, NS_NOTE, "喝茶", limit=5)
        assert [(h.id, h.fields) for h in hits] == [("note_1", {"file_id": "fil_1"})]
    finally:
        await _close(storage)


async def test_remove_and_rename_replaces_text() -> None:
    """改名后重写同一条索引，旧名搜不到；删了就搜不到，删不存在的是空操作。"""
    storage = MemoryStorage()
    idx = MemoryIndex(storage.index)
    await idx.put_entity(A, entity())
    await idx.put_entity(A, entity(name="张总", aliases=()))
    assert await idx.search(A, NS_ENTITY, "老张", limit=5) == []
    assert [h.id for h in await idx.search(A, NS_ENTITY, "张总", limit=5)] == ["ent_1"]
    await idx.remove(A, NS_ENTITY, "ent_1")
    await idx.remove(A, NS_ENTITY, "ent_1")
    assert await idx.search(A, NS_ENTITY, "张总", limit=5) == []


async def test_unknown_namespace_rejected() -> None:
    """只认三个命名空间，别的抛 ``ValueError``。"""
    idx = MemoryIndex(MemoryStorage().index)
    with pytest.raises(ValueError):
        await idx.search(A, "people.person", "老张", limit=5)
    with pytest.raises(ValueError):
        await idx.remove(A, "people.person", "ent_1")


async def _open(backend: str, tmp_path: Path) -> Storage:
    """按名字开一份存储。"""
    if backend == "memory":
        return MemoryStorage()
    return await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")


async def _close(storage: Storage) -> None:
    """SQLite 要关库；内存的不用。"""
    if isinstance(storage, SqliteStorage):
        await storage.close()
