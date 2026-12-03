"""实体服务的测试：建、改、取、找、主人自己、解析主语、上限与主人隔离。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION, NS_ENTITY
from server.contexts.memory.api import SubjectRef
from server.contexts.memory.application import Limits
from server.contexts.memory.application.entities import Entities
from server.contexts.memory.domain.errors import AmbiguousSubject, MemoryLimitReached
from server.contexts.memory.domain.model import SELF_ID, AssertionRecord, Revision
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

    from server.kernel.storage.ports import Storage

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
DOCS = MemoryDocuments()


def make(storage: Storage | None = None, limits: Limits | None = None) -> tuple[Entities, Storage]:
    """造实体服务与它用的存储（默认内存存储）。"""
    st: Storage = storage if storage is not None else MemoryStorage(clock=lambda: T0)
    return Entities(storage=lambda: st, clock=lambda: T0, limits=limits or Limits()), st


async def person(ents: Entities, name: str = "张三", **kw: Any) -> str:
    """建一个人物实体，交回 id。"""
    args: dict[str, Any] = {"kind": "person", "name": name, "label": OWNER_LABEL}
    args.update(kw)
    return (await ents.create(A, **args)).id


async def test_create_writes_doc_index_quota_and_event() -> None:
    """建实体：id 带前缀、文档与索引都在、配额加一、事件只带 id 与种类。"""
    ents, st = make()
    e = await ents.create(A, kind="person", name="张三", aliases=("老张",), label=OWNER_LABEL,
                          undo_id="und_1")
    assert e.id.startswith("ent_") and e.created_at == T0 and e.undo_ids == ("und_1",)
    got = await ents.get(A, e.id)
    assert got == e
    assert [h.id for h in await st.index.search(A, NS_ENTITY, "老张")] == [e.id]
    assert (await DOCS.quota(st.documents, A)).entities == 1
    events = await st.read(A)  # type: ignore[attr-defined]
    assert [(ev.type, ev.payload) for ev in events] == [
        ("memory.EntityCreated", {"entity_id": e.id, "kind": "person"})]


async def test_create_with_given_id_and_rejects_bad_input() -> None:
    """可以指定 id；种类 self、主人自己的 id、空名字、非事项带 matter_ref 都拒绝。"""
    ents, _ = make()
    assert await person(ents, entity_id="ent_1") == "ent_1"
    with pytest.raises(InvalidRequestError):
        await ents.create(A, kind="self", name="我", label=OWNER_LABEL)
    with pytest.raises(InvalidRequestError):
        await person(ents, entity_id=SELF_ID)
    with pytest.raises(InvalidRequestError):
        await person(ents, name="  ")
    with pytest.raises(InvalidRequestError):
        await person(ents, matter_ref="mat_1")
    with pytest.raises(InvalidRequestError):
        await ents.create(A, kind="planet", name="火星", label=OWNER_LABEL)  # type: ignore[arg-type]
    m = await ents.create(A, kind="matter", name="装修", matter_ref="mat_1", label=OWNER_LABEL)
    assert m.matter_ref == "mat_1"


async def test_entity_limit_rolls_back() -> None:
    """实体数到上限：抛 ``MemoryLimitReached``，什么都没写。"""
    ents, st = make(limits=Limits(max_entities=1))
    await person(ents)
    with pytest.raises(MemoryLimitReached):
        await person(ents, name="李四")
    assert len(await ents.find(A)) == 1
    assert len(await st.read(A)) == 1  # type: ignore[attr-defined]


async def test_get_follows_merged_into_and_require() -> None:
    """``get`` 顺着 ``merged_into`` 走到保留者；``follow=False`` 取它自己；没有的 require 抛。"""
    ents, st = make()
    keep, gone = await person(ents), await person(ents, name="张叁")
    await _mark_merged(st, gone, keep)
    got = await ents.get(A, gone)
    assert got is not None and got.id == keep
    raw = await ents.get(A, gone, follow=False)
    assert raw is not None and raw.merged_into == keep
    assert (await ents.require(A, keep)).id == keep
    with pytest.raises(NotFoundError):
        await ents.require(A, "ent_none")


async def test_find_by_kind_name_alias_and_index() -> None:
    """找实体：精确名字与别名在前，再是检索命中；按种类过滤；不含已合并的。"""
    ents, st = make()
    zs = await person(ents, aliases=("老张",))
    zjg = await person(ents, name="张建国")
    org = await ents.create(A, kind="organization", name="张记饭馆", label=OWNER_LABEL)
    merged = await person(ents, name="老张头")
    await _mark_merged(st, merged, zs)
    assert [e.id for e in await ents.find(A, q="老张")] == [zs]
    assert [e.id for e in await ents.find(A, q="张三")] == [zs]
    assert {e.id for e in await ents.find(A, q="张")} == {zs, zjg, org.id}
    assert [e.id for e in await ents.find(A, kind="organization")] == [org.id]
    assert {e.id for e in await ents.find(A, kind="person")} == {zs, zjg}
    assert len(await ents.find(A, q="张", limit=1)) == 1
    with pytest.raises(InvalidRequestError):
        await ents.find(A, q="  ")


async def test_self_entity_is_created_once() -> None:
    """主人自己按需建，固定 id，再取不重复建。"""
    ents, st = make()
    async with st.unit_of_work(A) as uow:
        me = await ents.self_entity_in(uow, A)
        again = await ents.self_entity_in(uow, A)
    assert me.id == SELF_ID == again.id and me.kind == "self"
    assert me.label.trust == "owner"
    assert (await DOCS.quota(st.documents, A)).entities == 1


async def test_resolve_subjects() -> None:
    """解析主语：实体 id、"self"、主人自己的引用、按种类与名字精确匹配；不建时找不到给 None。"""
    ents, st = make()
    zs = await person(ents, aliases=("老张",))
    async with st.unit_of_work(A) as uow:
        assert (await ents.resolve_in(uow, A, zs, create=False)).id == zs  # type: ignore[union-attr]
        assert await ents.resolve_in(uow, A, "self", create=False) is None
        me = await ents.resolve_in(uow, A, SubjectRef("self", "随便"), create=True)
        assert me is not None and me.id == SELF_ID
        assert (await ents.resolve_in(uow, A, "self", create=False)).id == SELF_ID  # type: ignore[union-attr]
        hit = await ents.resolve_in(uow, A, SubjectRef("person", " 老张 "), create=False)
        assert hit is not None and hit.id == zs
        assert await ents.resolve_in(uow, A, SubjectRef("organization", "老张"),
                                     create=False) is None
        new = await ents.resolve_in(uow, A, SubjectRef("organization", "老张"), create=True,
                                    label=OWNER_LABEL)
        assert new is not None and new.kind == "organization" and new.name == "老张"
        with pytest.raises(NotFoundError):
            await ents.resolve_in(uow, A, "ent_none", create=True)


async def test_resolve_ambiguous_name() -> None:
    """同名同种类的实体不止一个：抛 ``AmbiguousSubject``。"""
    ents, st = make()
    await person(ents)
    await person(ents)
    async with st.unit_of_work(A) as uow:
        with pytest.raises(AmbiguousSubject):
            await ents.resolve_in(uow, A, SubjectRef("person", "张三"), create=True)


async def test_update_renames_and_reindexes_assertions() -> None:
    """改名：实体索引与它在用断言的索引都换成新名字；挂上撤回句柄。"""
    ents, st = make()
    zs = await person(ents)
    await _seed_assertion(st, zs, "张三")
    e = await ents.update(A, zs, name="张老三", aliases=("三哥",), undo_id="und_9")
    assert e.name == "张老三" and e.aliases == ("三哥",) and e.undo_ids == ("und_9",)
    assert [h.id for h in await st.index.search(A, NS_ENTITY, "三哥")] == [zs]
    assert await st.index.search(A, NS_ENTITY, "张三") == []
    assert [h.id for h in await st.index.search(A, NS_ASSERTION, "张老三 杭州")] == ["asr_1"]
    with pytest.raises(InvalidRequestError):
        await ents.update(A, zs, name=" ")


async def test_update_merged_entity_conflicts() -> None:
    """已合并的实体不能改：先拆开或改保留者。"""
    ents, st = make()
    keep, gone = await person(ents), await person(ents, name="张叁")
    await _mark_merged(st, gone, keep)
    with pytest.raises(ConflictError):
        await ents.update(A, gone, name="新名字")


async def test_owner_isolation() -> None:
    """主人 B 用 A 的实体 id：取不到、改不了、找不到、解析不到。"""
    ents, st = make()
    zs = await person(ents, aliases=("老张",))
    assert await ents.get(B, zs) is None
    assert await ents.find(B, q="老张") == [] and await ents.find(B) == []
    with pytest.raises(NotFoundError):
        await ents.update(B, zs, name="越权")
    with pytest.raises(NotFoundError):
        await ents.require(B, zs)
    async with st.unit_of_work(B) as uow:
        with pytest.raises(NotFoundError):
            await ents.resolve_in(uow, B, zs, create=False)


async def test_two_char_name_on_sqlite(tmp_path: Path) -> None:
    """SQLite 存储上两个字的名字与别名照样找得到。"""
    st = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    try:
        ents, _ = make(st)
        zs = await person(ents, aliases=("老张",))
        assert [e.id for e in await ents.find(A, q="老张")] == [zs]
        assert [e.id for e in await ents.find(A, q="张")] == [zs]
    finally:
        await st.close()


async def _mark_merged(st: Storage, gone: str, keep: str) -> None:
    """把实体 ``gone`` 标成已并进 ``keep``（合并由后续任务做，这里直接改文档）。"""
    async with st.unit_of_work(A) as uow:
        found = await DOCS.entity(uow.documents, A, gone)
        assert found is not None
        await DOCS.put_entity(uow, A, replace(found[0], merged_into=keep),
                              expected_version=found[1])


async def _seed_assertion(st: Storage, subject_id: str, name: str) -> None:
    """直接放一条在用断言与它的索引。"""
    rev = Revision(id="rev_1", assertion_id="asr_1", subject_id=subject_id, predicate="city",
                   value="杭州", provenance="owner_said", source_kind="owner_message",
                   source_ref=None, confidence=1.0, valid_from=None, valid_to=None,
                   recorded_at=T0, applies_to=None, label=OWNER_LABEL)
    rec = AssertionRecord(id="asr_1", state="active", current=rev, is_preference=False,
                          undo_ids=(), batch_id=None, created_at=T0)
    async with st.unit_of_work(A) as uow:
        await DOCS.put_assertion(uow, A, rec, expected_version=None)
        await st.index.upsert(A, NS_ASSERTION, "asr_1", f"{name} 城市 杭州",
                              fields={"subject_id": subject_id})
