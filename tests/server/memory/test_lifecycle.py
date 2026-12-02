"""实体生命周期的测试：合并重复、拆开、忘掉实体与主人隔离。

对应设计稿第 6 节验收 8、9（实体入口）与 5.4「忘掉一个实体」。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION, NS_ENTITY
from server.contexts.memory.api import AssertionDraft
from server.contexts.memory.application import Limits
from server.contexts.memory.application.lifecycle import EntityLifecycle
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.domain.model import SELF_ID
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import scope_for

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
DOCS = MemoryDocuments()


class Clock:
    """每读一次往后走一秒的假时钟。"""

    def __init__(self) -> None:
        """从 ``T0`` 开始。"""
        self.n = 0

    def __call__(self) -> datetime:
        """当前时间。"""
        self.n += 1
        return T0.replace(second=self.n % 60, minute=self.n // 60)


class World:
    """测试用的记忆服务、生命周期与内存存储。"""

    def __init__(self) -> None:
        """造存储、服务与 ``EntityLifecycle``。"""
        self.st = MemoryStorage(clock=lambda: T0)
        clock = Clock()
        limits = Limits()
        self.mem = MemoryService(storage=lambda: self.st, clock=clock, limits=limits)
        self.life = EntityLifecycle(storage=lambda: self.st, clock=clock, limits=limits,
                                    entities=self.mem.entities_svc, ledger=self.mem.ledger)

    async def person(self, name: str, *aliases: str, undo_id: str | None = None) -> str:
        """建一个人物实体，交回 id。"""
        e = await self.mem.entities_svc.create(A, kind="person", name=name, aliases=aliases,
                                               label=OWNER_LABEL, undo_id=undo_id)
        return e.id

    async def say(self, subject: str, predicate: str, value: str, *,
                  undo_id: str | None = None) -> str:
        """给某实体记一条主人说的断言，交回断言 id。"""
        draft = AssertionDraft(subject=subject, predicate=predicate, value=value,
                               provenance="owner_said", source_kind="owner_message",
                               source_ref="msg_1", label=OWNER_LABEL)
        return (await self.mem.ledger.record(A, draft, undo_id=undo_id)).id

    async def ids_of(self, subject: str) -> list[str]:
        """``find(subject=...)`` 交回的断言 id（在用的）。"""
        return [a.id for a in await self.mem.find(A, subject=subject, limit=100)]

    async def dump(self) -> str:
        """主人 A 的全部文档体、索引条目与事件载荷，转成一段 JSON 文字。"""
        docs: list[Any] = []
        for collection in await self.st.collections(A):
            page = await self.st.documents.query(A, collection, limit=1000)
            docs.extend((d.id, d.body) for d in page.items)
        events = [(e.type, e.payload) for e in await self.st.read(A)]
        return json.dumps([docs, await self.st.index_entries(A), events], ensure_ascii=False)


async def test_merge_and_unmerge() -> None:
    """验收 8：两位「张三」合并后断言都挂在保留者上、不重复；拆开后各回原样，合并后改过的也搬回。"""
    w = World()
    z1 = await w.person("张三")
    z2 = await w.person("张三", "老张")
    a1 = await w.say(z1, "city", "杭州")
    a2 = await w.say(z2, "works_at", "甲公司")
    a3 = await w.say(z2, "title", "总监")
    gone = await w.say(z2, "occupation", "工程师")
    await w.mem.ledger.retract(A, gone)
    assert len(await w.mem.entities(A, q="张三")) == 2

    keep = await w.life.merge(A, z1, z2, undo_id="und_m")
    assert keep.id == z1 and keep.aliases == ("老张",) and keep.undo_ids == ("und_m",)
    ids = await w.ids_of(z1)
    assert sorted(ids) == sorted([a1, a2, a3]) and len(ids) == len(set(ids))
    assert await w.ids_of(z2) == ids  # 被合并者的 id 顺着走到保留者，不出第二份
    assert [e.id for e in await w.mem.entities(A, q="张三")] == [z1]
    assert (await w.mem.ledger.get(A, gone)).current.subject_id == z1
    assert ("memory.entity", z2) not in await w.st.index_entries(A)
    merged = await w.mem.entities_svc.get(A, z2, follow=False)
    assert merged is not None and merged.merged_into == z1
    assert set(merged.merge_moves) == {a2, a3, gone} and merged.merged_aliases == ("老张",)
    hist = await w.mem.ledger.history(A, a2)
    assert [r.subject_id for r in hist] == [z2, z1]
    assert hist[0].value == hist[1].value and hist[0].id != hist[1].id

    await w.mem.correct(A, a2, "乙公司")  # 合并之后又改过
    back = await w.life.unmerge(A, z2)
    assert back.id == z2 and back.merged_into is None
    assert back.merge_moves == () and back.merged_aliases == ()
    assert await w.ids_of(z1) == [a1]
    assert sorted(await w.ids_of(z2)) == sorted([a2, a3])
    assert (await w.mem.ledger.get(A, a2)).current.value == "乙公司"
    assert (await w.mem.ledger.get(A, gone)).current.subject_id == z2
    assert (await w.mem.ledger.get(A, gone)).state == "retracted"
    restored = await w.mem.entities_svc.get(A, z1)
    assert restored is not None and restored.aliases == ()
    assert len(await w.mem.entities(A, q="张三")) == 2
    assert ("memory.entity", z2) in await w.st.index_entries(A)
    types = [e.type for e in await w.st.read(A)]
    assert "memory.EntityMerged" in types and "memory.EntityUnmerged" in types
    for e in await w.st.read(A):
        if e.type in ("memory.EntityMerged", "memory.EntityUnmerged"):
            assert e.payload == {"entity_id": z1, "merged_id": z2}


async def test_merge_aliases_union() -> None:
    """别名取并集：被合并者的名字与别名里保留者没有的，都进保留者并记进 ``merged_aliases``。"""
    w = World()
    z1 = await w.person("张三", "老张")
    z2 = await w.person("张小三", "老张", "三哥")
    keep = await w.life.merge(A, z1, z2)
    assert keep.aliases == ("老张", "张小三", "三哥")
    assert [e.id for e in await w.mem.entities(A, q="三哥")] == [z1]
    merged = await w.mem.entities_svc.get(A, z2, follow=False)
    assert merged is not None and merged.merged_aliases == ("张小三", "三哥")
    await w.life.unmerge(A, z2)
    restored = await w.mem.entities_svc.get(A, z1)
    assert restored is not None and restored.aliases == ("老张",)


async def test_merge_rejects_bad_pairs() -> None:
    """自己并自己、并主人自己、种类不同、任一方已被合并 → 无效请求；没合并过的拆开 → 冲突。"""
    w = World()
    z1, z2, z3 = await w.person("张三"), await w.person("李四"), await w.person("王五")
    await w.say("self", "city", "北京")  # 让主人自己那个实体存在
    org = (await w.mem.entities_svc.create(A, kind="organization", name="甲公司",
                                           label=OWNER_LABEL)).id
    for keep, merge in ((z1, z1), (z1, SELF_ID), (SELF_ID, z1), (z1, org)):
        with pytest.raises(InvalidRequestError):
            await w.life.merge(A, keep, merge)
    await w.life.merge(A, z1, z2)
    for keep, merge in ((z3, z2), (z2, z3)):
        with pytest.raises(InvalidRequestError):
            await w.life.merge(A, keep, merge)
    with pytest.raises(ConflictError):
        await w.life.unmerge(A, z1)
    with pytest.raises(ConflictError):
        await w.life.unmerge(A, z3)


async def test_unmerge_refuses_when_keeper_merged_again() -> None:
    """保留者之后又并进了别处：先拆开它，否则搬不回原样，抛冲突。"""
    w = World()
    z1, z2, z3 = await w.person("张三"), await w.person("张三"), await w.person("张三")
    await w.say(z2, "city", "杭州")
    await w.life.merge(A, z1, z2)
    await w.life.merge(A, z3, z1)
    with pytest.raises(ConflictError):
        await w.life.unmerge(A, z2)
    await w.life.unmerge(A, z1)
    await w.life.unmerge(A, z2)
    assert len(await w.ids_of(z2)) == 1


async def test_forget_entity_removes_everything() -> None:
    """忘掉实体：它的断言、指向它的关系、被并进它的实体、索引全没了；事件只有 id，句柄都交出去。"""
    w = World()
    z1 = await w.person("张三", undo_id="und_e1")
    z2 = await w.person("张小三", "三哥", undo_id="und_e2")
    z3 = await w.person("李四")
    await w.say(z1, "city", "杭州", undo_id="und_a1")
    await w.say(z2, "works_at", "甲公司", undo_id="und_a2")
    rel = await w.say(z3, "rel.colleague", z1, undo_id="und_r")
    keep_rel = await w.say(z1, "rel.colleague", z3)
    other = await w.say(z3, "title", "经理")
    await w.life.merge(A, z1, z2, undo_id="und_m")
    before = (await DOCS.quota(w.st.documents, A))

    await w.life.forget_entity(A, z1)

    for eid in (z1, z2):
        assert await w.mem.entities_svc.get(A, eid, follow=False) is None
    for aid in (rel, keep_rel):
        with pytest.raises(NotFoundError):
            await w.mem.ledger.get(A, aid)
    assert await w.ids_of(z3) == [other]
    left = await DOCS.all_assertions(w.st.documents, A)
    assert [a.id for a, _ in left] == [other]
    revisions = await DOCS.revisions_of(w.st.documents, A, rel)
    assert revisions == []
    entries = await w.st.index_entries(A)
    assert {(NS_ENTITY, z3), (NS_ASSERTION, other)} <= set(entries)
    assert all(i not in (z1, z2) for _, i in entries)
    assert await w.mem.entities(A, q="张三") == [] and await w.mem.entities(A, q="三哥") == []
    after = await DOCS.quota(w.st.documents, A)
    assert after.entities == before.entities - 2 and after.assertions == before.assertions - 4
    text = await w.dump()
    for secret in ("张三", "张小三", "三哥", "杭州", "甲公司"):
        assert secret not in text
    evs = [(e.type, e.payload) for e in await w.st.read(A)]
    forgotten = [p for t, p in evs if t == "memory.EntityForgotten"]
    assert sorted(p["entity_id"] for p in forgotten) == sorted([z1, z2])
    summary = [p for t, p in evs if t == "memory.AssertionForgotten"]
    assert len(summary) == 1 and summary[0]["kind"] == "entity"
    assert summary[0]["target_id"] == z1
    undo = summary[0]["undo_ids"]
    assert sorted(undo) == ["und_a1", "und_a2", "und_e1", "und_e2", "und_m", "und_r"]
    assert len(undo) == len(set(undo))


async def test_forget_merged_entity_by_id() -> None:
    """被并进别处的实体按 id 忘它本身：保留者留着，并进来的别名从保留者身上去掉；
    合并时从它搬过去的断言一并忘掉（设计稿 5.4：忘掉实体就是忘掉它的全部断言），保留者自己的留着。"""
    w = World()
    z1 = await w.person("张三")
    z2 = await w.person("张小三", "三哥")
    kept = await w.say(z1, "title", "经理")
    await w.say(z2, "city", "杭州")
    await w.life.merge(A, z1, z2)
    await w.life.forget_entity(A, z2)
    assert await w.mem.entities_svc.get(A, z2, follow=False) is None
    keep = await w.mem.entities_svc.get(A, z1)
    assert keep is not None and keep.aliases == ()
    assert await w.mem.entities(A, q="三哥") == []
    assert await w.ids_of(z1) == [kept]
    assert "杭州" not in await w.dump()


async def test_forget_self_rejected() -> None:
    """主人自己不能忘。"""
    w = World()
    await w.say("self", "city", "北京")
    with pytest.raises(InvalidRequestError):
        await w.life.forget_entity(A, SELF_ID)
    assert await w.mem.entities_svc.get(A, SELF_ID) is not None


async def test_lifecycle_isolated() -> None:
    """验收 9：主人 B 用主人 A 的实体 id 合并、拆开、忘掉，一律 ``NotFoundError``，A 的不受影响。"""
    w = World()
    z1, z2 = await w.person("张三"), await w.person("张三")
    await w.say(z2, "city", "杭州")
    b1 = (await w.mem.entities_svc.create(B, kind="person", name="张三",
                                          label=OWNER_LABEL)).id
    calls = [w.life.merge(B, z1, z2), w.life.merge(B, b1, z2), w.life.merge(B, z1, b1),
             w.life.unmerge(B, z2), w.life.forget_entity(B, z1)]
    for call in calls:
        with pytest.raises(NotFoundError):
            await call
    await w.life.merge(A, z1, z2)
    with pytest.raises(NotFoundError):
        await w.life.unmerge(B, z2)
    with pytest.raises(NotFoundError):
        await w.life.forget_entity(B, z2)
    assert len(await w.ids_of(z1)) == 1
    merged = await w.mem.entities_svc.get(A, z2, follow=False)
    assert merged is not None and merged.merged_into == z1
