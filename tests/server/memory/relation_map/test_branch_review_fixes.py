"""全分支评审的修复（每条一个用例）。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.memory.adapters.index import NS_ASSERTION
from server.contexts.memory.adapters.map_docs import VectorMark, VectorState
from server.contexts.memory.api import AssertionDraft
from server.contexts.memory.application.map_rebuild import MapRebuild
from server.contexts.memory.application.service import MemoryService
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.storage.vector_sqlite import SqliteVectorIndex
from tests.server.memory._env import Env
from tests.server.memory.relation_map._rig import A, Rig, VectorRig

if TYPE_CHECKING:
    from pathlib import Path


async def test_rebuild_projects_memory_written_while_off() -> None:
    """段关着时记下的关系与矛盾，开段后重建一次就和现算的一样（阻塞 1）。"""
    off = Rig(relation_map=False)
    li = await off.entity_id_or_new("老李")
    await off.say("老周", "rel.colleague", li)
    await off.say("老张", "works_at", "华辰")
    await off.say(await off.entity_id("老张"), "works_at", "宁远")
    live_rel = await off.mem.related(A, text="老周", hops=1)
    assert len(live_rel) == 1 and len(await off.mem.contradictions(A)) == 1
    on = MemoryService(storage=lambda: off.st, clock=off.now, relation_map=True)
    assert on.projection is not None
    assert await on.related(A, text="老周", hops=1) == []  # 还没重建
    rebuild = MapRebuild(storage=lambda: off.st, projection=on.projection,
                         scheduler=lambda: None, clock=off.now)  # type: ignore[arg-type,return-value]
    assert await rebuild.run(A) == 3
    rels = await on.related(A, text="老周", hops=1)
    assert [(r.object_id, r.assertion_ids) for r in rels] == [
        (r.object_id, r.assertion_ids) for r in live_rel]
    assert len(await on.contradictions(A)) == 1
    assert await rebuild.run(A) == 3 and len(await on.contradictions(A, state="all")) == 1


async def test_alias_rename_and_merge_keep_mentions() -> None:
    """先记「下周和老王一起吃饭」再给王建国加别名老王：提及边在；合并后指向保留的那位（阻塞 2）。"""
    r = Rig()
    await r.say("陈姐", "note.安排", "下周和老王一起吃饭")
    wang = await r.entity_id_or_new("王建国")
    await r.mem.entities_svc.update(A, wang, aliases=["老王"])
    assert [x.object_id for x in await r.mem.related(A, text="陈姐", hops=1)] == [wang]
    await r.mem.entities_svc.update(A, wang, name="王建业", aliases=["老王"])
    assert [x.object_id for x in await r.mem.related(A, text="陈姐", hops=1)] == [wang]
    keep = await r.entity_id_or_new("王总")
    await r.mem.lifecycle.merge(A, keep, wang)
    assert [x.object_id for x in await r.mem.related(A, text="陈姐", hops=1)] == [keep]
    assert [x.subject_name for x in await r.mem.related(A, entity_id=keep, hops=1)] == ["王总"]


async def test_resolve_keep_is_atomic() -> None:
    """留一条、撤回其余：第二条撤回失败时第一条也不撤（全分支评审应修 2）。"""
    env = Env(relation_map=True)
    zhang = (await env.ok("memory.create_entity", {"kind": "person", "name": "老张"})).data["id"]
    ids = [(await env.ok("memory.record", {"subject": zhang, "predicate": "city", "value": v,
                                           "provenance": "owner_said"})).data["id"]
           for v in ("北京", "上海", "广州")]
    (c,) = (await env.query("memory.contradictions", {}))["contradictions"]
    real, calls = env.mem.ledger.retract_in, []

    async def flaky(*a: Any, **kw: Any) -> Any:
        """第二次撤回出错。"""
        calls.append(a)
        if len(calls) == 2:
            raise RuntimeError("注入的错")
        return await real(*a, **kw)

    env.mem.ledger.retract_in = flaky  # type: ignore[method-assign]
    with pytest.raises(RuntimeError):
        await env.run("memory.resolve_contradiction", {"contradiction_id": c["id"],
                                                       "keep_assertion_id": ids[0]})
    assert [(await env.mem.ledger.get(A, i)).state for i in ids] == ["active"] * 3


async def test_rolled_back_entity_not_linked() -> None:
    """事务回滚了的组织不会被后来的任职连上（名册缓存的幻影，应修 3）。"""
    r = Rig()
    await r.say("老周", "works_at", "宁远")  # 名册先建起来
    with pytest.raises(RuntimeError):
        async with r.st.unit_of_work(A) as uow:
            await r.mem.entities_svc.create_in(uow, A, kind="organization", name="华辰",
                                               label=OWNER_LABEL)
            raise RuntimeError("注入的错")
    await r.say("老张", "works_at", "华辰")
    (rel,) = await r.mem.related(A, text="老张", hops=1)
    assert rel.object_id.startswith("nm_") and rel.object_name == "华辰"


async def test_full_recovers_soon_after_forget() -> None:
    """满了之后忘掉：不等 6 小时的重试，短延迟就排上（应修 4）。"""
    r = VectorRig()
    await r.say("老张", "note.备注", "一件事")
    async with r.st.unit_of_work(A) as uow:
        assert r.mem.projection is not None
        await r.mem.projection.maps.put_state(uow, A, VectorState(
            model="fake/a@64", status="full", eligible=1, indexed=1, cursor=None,
            last_error=None, updated_at=r.now()), OWNER_LABEL)
    await r.scheduler.schedule(A, key="memory.vector_sweep", at=r.now() + timedelta(hours=6),
                               topic="memory.vector_sweep", payload={})
    await r.sweep.nudge(A)
    (timer,) = await r.scheduler.pending(A, topic="memory.vector_sweep")
    assert timer.at - r.now() <= timedelta(minutes=1)


async def test_stale_mark_sha_does_not_spin() -> None:
    """标记里的正文哈希过时：这一轮改成现在的并建好，不在同一批空转（应修 5）。"""
    r = VectorRig()
    a = await r.say("张伟", "note.供应", "电池供应要断档")
    assert r.mem.projection is not None
    maps = r.mem.projection.maps
    async with r.st.unit_of_work(A) as uow:
        mark = await maps.mark(uow.documents, A, a.id)
        assert mark is not None
        await maps.put_mark(uow, A, VectorMark(**{**mark.__dict__, "text_sha": "stale"}))
    await r.settle()
    assert await r.index.count(A, NS_ASSERTION) == 1
    assert len(r.embedder.calls) == 1


async def test_forget_rolls_back_with_vector(tmp_path: Path) -> None:
    """服务层：同一事务里忘掉一条并出错，断言与向量一起回滚（6.1 第 5 条）。"""
    st = await SqliteStorage.open(tmp_path / "v.db", blob_dir=tmp_path / "b",
                                  migration_sets=("core", "memory_vector"))
    try:
        r = VectorRig()
        index = SqliteVectorIndex.of(st)
        r.index = index  # type: ignore[assignment]
        mem = MemoryService(storage=lambda: st, clock=r.now, relation_map=True,
                            vectors=r.mem.semantic_search.deps.__class__(  # type: ignore[union-attr]
                                index=lambda: index, embedder=lambda: r.embedder,
                                budget=lambda: r.budget))
        a = await mem.record(A, AssertionDraft(subject="self", predicate="note.备注", value="x",
                                               provenance="owner_said",
                                               source_kind="conversation", source_ref=None,
                                               label=OWNER_LABEL))
        await index.upsert(A, NS_ASSERTION, a.id, (1.0, 0.0), model="m", label=OWNER_LABEL)
        rec = await mem.ledger.get(A, a.id)
        with pytest.raises(RuntimeError):
            async with st.unit_of_work(A) as uow:
                await mem.ledger.forget_in(uow, A, rec)
                raise RuntimeError("注入的错")
        assert await index.count(A, NS_ASSERTION) == 1
        assert (await mem.ledger.get(A, a.id)).state == "active"
    finally:
        await st.close()
