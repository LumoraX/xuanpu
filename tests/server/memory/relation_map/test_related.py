"""关系投影：三种边、两跳、名字节点、标签、忘掉、合并、隔离与关着时不写（N5 设计稿 6.1 第 2、5、11、12、15 条）。"""

from __future__ import annotations

import pytest

from server.contexts.memory.adapters.map_docs import RELATIONS
from server.kernel.scope import Compartment, Label, Scope
from tests.server.memory.relation_map._rig import A, B, Rig

WANG_AT = ("王总", "works_at", "启明资本")
CHEN_CV = ("陈姐", "履历", "2019到2023年在启明资本投资部")


@pytest.mark.parametrize("order", ["works_at_first", "note_first"])
async def test_two_hops_through_name_node(order: str) -> None:
    """「启明资本的王总」：王总—任职—启明资本—提及—陈姐，交回恰好一条两跳推演，断言恰为这两条。"""
    r = Rig()
    first, second = (WANG_AT, CHEN_CV) if order == "works_at_first" else (CHEN_CV, WANG_AT)
    a1 = await r.say(*first)
    a2 = await r.say(*second)
    rels = await r.mem.related(A, text="启明资本的王总", hops=2)
    two = [x for x in rels if x.hops == 2]
    assert len(two) == 1
    assert two[0].provenance == "inferred" and set(two[0].assertion_ids) == {a1.id, a2.id}
    assert two[0].object_name == "陈姐" and two[0].relation_id is None
    one = [x for x in rels if x.hops == 1 and x.subject_name == "王总"]
    assert [(x.predicate, x.object_name, x.provenance) for x in one] == [
        ("works_at", "启明资本", "owner_said")]
    assert one[0].relation_id is not None and one[0].relation_id.startswith("rln_")


async def test_works_at_org_entity_and_rel_edges() -> None:
    """任职写名字、对得上组织实体就连实体；``rel.*`` 连实体；事件只带 id。"""
    r = Rig()
    await r.say("启明资本", "city", "上海", kind="organization")
    org = await r.entity_id("启明资本")
    await r.say(*WANG_AT)
    wang = await r.entity_id("王总")
    await r.say("老周", "rel.colleague", wang)
    rels = await r.mem.related(A, entity_id=wang, hops=1)
    assert {(x.predicate, x.object_id) for x in rels} == {
        ("works_at", org), ("rel.colleague", await r.entity_id("老周"))}
    linked = r.events("memory.RelationLinked")
    assert len(linked) == 2
    assert all("王总" not in str(p) and "启明资本" not in str(p) for p in linked)


async def test_external_support_makes_path_external() -> None:
    """外部待核实的断言撑起的边照样建，整条路的标签是外部的。"""
    r = Rig()
    await r.say(*WANG_AT)
    await r.heard("陈姐", "履历", "听说在启明资本待过")
    rels = await r.mem.related(A, text="王总", hops=2)
    far = [x for x in rels if x.object_name == "陈姐"]
    assert far and far[0].label.trust == "external"


async def test_forget_removes_from_projection() -> None:
    """忘掉一条：边上没有它；忘掉实体：以它为头的边为 0；撤回后不出，恢复后又出。"""
    r = Rig()
    a1 = await r.say(*WANG_AT)
    a2 = await r.say(*CHEN_CV)
    await r.mem.forget(A, a2.id)
    assert all(a2.id not in d.body["assertion_ids"] for d in await r.edges())
    assert [x.object_name for x in await r.mem.related(A, text="王总", hops=2)] == ["启明资本"]
    await r.mem.ledger.retract(A, a1.id)
    assert await r.mem.related(A, text="王总", hops=2) == []
    await r.mem.ledger.restore(A, a1.id, revision_id=a1.revision_id, state="active")
    assert len(await r.mem.related(A, text="王总", hops=2)) == 1
    wang = await r.entity_id("王总")
    await r.mem.lifecycle.forget_entity(A, wang)
    assert [d for d in await r.edges()
            if wang in (d.body["subject_id"], d.body["object_id"])] == []


async def test_rollback_keeps_projection_consistent() -> None:
    """同一事务里出错：断言与边一起回滚。"""
    r = Rig()
    await r.say(*WANG_AT)
    from server.contexts.memory.api import AssertionDraft, SubjectRef
    from server.kernel.scope import OWNER_LABEL

    draft = AssertionDraft(subject=SubjectRef("person", "陈姐"), predicate="note.履历",
                           value=CHEN_CV[2], provenance="owner_said", source_kind="conversation",
                           source_ref=None, label=OWNER_LABEL)
    before = len(await r.edges())
    with pytest.raises(RuntimeError):
        async with r.st.unit_of_work(A) as uow:
            await r.mem.ledger.record_in(uow, A, draft)
            raise RuntimeError("注入的错")
    assert len(await r.edges()) == before
    assert await r.mem.find(A, text="投资部") == []


async def test_merge_moves_edges() -> None:
    """把「王总监」并进「王总」：王总监的边挪到王总身上；拆开又回去。"""
    r = Rig()
    await r.say(*WANG_AT)
    await r.say("王总监", "rel.friend", await r.entity_id_or_new("老周"))
    wang, wang2 = await r.entity_id("王总"), await r.entity_id("王总监")
    await r.mem.lifecycle.merge(A, wang, wang2)
    names = {x.object_name for x in await r.mem.related(A, entity_id=wang, hops=1)}
    assert names == {"启明资本", "老周"}
    await r.mem.lifecycle.unmerge(A, wang2)
    names = {x.object_name for x in await r.mem.related(A, entity_id=wang, hops=1)}
    assert names == {"启明资本"}


async def test_isolation_and_compartments() -> None:
    """主人 B 拿不到 A 的任何边；组织隔间的断言不在私人隔间连边。"""
    r = Rig()
    await r.say(*WANG_AT)
    await r.say(*CHEN_CV)
    assert await r.mem.related(B, text="启明资本的王总") == []
    assert await r.edges(B) == []
    realm = Scope(A.owner_id, Compartment("realm", "r1"), A.actor)
    await r.say("赵总", "works_at", "启明资本", scope=realm, label=Label(realm.compartment, "owner"))
    names = {x.object_name for x in await r.mem.related(A, text="启明资本", hops=2)}
    assert "赵总" not in names and "王总" in names


async def test_off_writes_nothing() -> None:
    """段关着：账本事务里没有任何本线集合的写入，``related`` 现算。"""
    r = Rig(relation_map=False)
    await r.say(*WANG_AT)
    zhou = await r.say("老周", "rel.friend", await r.entity_id("王总"))
    for coll in (RELATIONS, "memory.contradiction", "memory.vector_mark", "memory.vector_state"):
        assert await r.docs(coll) == []
    rels = await r.mem.related(A, text="老周", hops=1)
    assert [(x.object_name, x.assertion_ids, x.relation_id) for x in rels] == [
        ("王总", (zhou.id,), None)]
