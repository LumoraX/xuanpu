"""隔离与删除专项评审的修复（每条一个先红后绿的用例）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.memory.adapters.index import NS_ASSERTION
from server.contexts.memory.adapters.map_docs import RELATION_NODES, VECTOR_MARKS
from server.contexts.memory.application.service import MemoryService
from server.kernel.config_sections.steward import BUTLER_DENIED_COMMANDS
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import Compartment, Label, Scope
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.storage.vector_sqlite import SqliteVectorIndex
from tests.server.memory._env import Env
from tests.server.memory.relation_map._rig import A, VectorRig

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from server.kernel.models.ports import UsagePurpose, Vector


async def test_segment_off_still_erases_leftovers() -> None:
    """段开过又关：忘掉、撤回照样删掉开段时留下的向量、标记、边与矛盾里的 id（阻塞 2）。"""
    r = VectorRig()
    note = await r.say("陈姐", "履历", "和王总共过事")
    await r.say("王总", "公司", "启明资本")
    a = await r.say("老张", "works_at", "华辰")
    zhang = await r.entity_id("老张")
    await r.say(zhang, "works_at", "宁远")
    await r.settle()
    assert await r.index.count(A, NS_ASSERTION) >= 3
    off = MemoryService(storage=lambda: r.st, clock=r.now, erase_index=lambda: r.index)
    await off.forget(A, note.id)
    await off.forget(A, a.id)
    assert all(note.id not in d.body["assertion_ids"] for d in await r.edges())
    assert all(a.id not in d.body["assertion_ids"] for d in await r.ctrs())
    assert note.id not in {d.id for d in await r.docs(VECTOR_MARKS)}
    assert (NS_ASSERTION, note.id) not in await r.index.index_entries(A)
    assert off.projection is None  # 段关着：读的口径仍是现算


async def test_vector_erase_without_table(tmp_path: Path) -> None:
    """从没开过语义索引的库（没有向量表）注销照常：没什么可删（阻塞 2 的配套）。"""
    st = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "b")
    try:
        await SqliteVectorIndex.of(st).erase(A)
    finally:
        await st.close()


async def test_forget_entity_clears_other_compartments() -> None:
    """私人隔间忘掉一个人：组织隔间里以他为头的边、节点文档、矛盾里的 id 都删干净（应修 3）。"""
    r = VectorRig()
    realm = Scope(A.owner_id, Compartment("realm", "r1"), A.actor)
    rl = Label(realm.compartment, "owner")
    li = await r.entity_id_or_new("李四")
    zhou = await r.entity_id_or_new("老周")
    await r.say(li, "rel.friend", zhou, scope=realm, label=rl)
    a1 = await r.say(li, "works_at", "华辰", scope=realm, label=rl)
    await r.say(li, "works_at", "宁远", scope=realm, label=rl)
    assert await r.edges(realm) and await r.ctrs(realm)
    await r.mem.lifecycle.forget_entity(A, li)
    assert [d for d in await r.edges(realm)
            if li in (d.body["subject_id"], d.body["object_id"])] == []
    assert li not in {d.id for d in await r.docs(RELATION_NODES, realm)}
    assert all(a1.id not in d.body["assertion_ids"] for d in await r.ctrs(realm))


async def test_sweep_does_not_resurrect_forgotten() -> None:
    """向量化期间断言被忘掉：这一轮不把标记与向量写回去（应修 4）。"""
    r = VectorRig()
    a = await r.say("张伟", "note.供应", "电池供应要断档")
    original = r.embedder.embed

    async def forget_meanwhile(scope: Any, texts: Sequence[str], *,
                               purpose: UsagePurpose) -> list[Vector]:
        """向量化的同时主人忘掉了这条。"""
        out = await original(scope, texts, purpose=purpose)
        await r.mem.forget(A, a.id)
        return out

    r.embedder.embed = forget_meanwhile  # type: ignore[method-assign]
    await r.settle()
    assert await r.index.count(A, NS_ASSERTION) == 0
    assert await r.docs(VECTOR_MARKS) == []


async def test_reopen_only_restores_its_own_assertions() -> None:
    """撤回裁决只能恢复这处矛盾里的断言；它在管家的拒绝清单里（应修 5）。"""
    assert "memory.reopen_contradiction" in BUTLER_DENIED_COMMANDS
    env = Env(relation_map=True)
    zhang = (await env.ok("memory.create_entity", {"kind": "person", "name": "老张"})).data["id"]
    for v in ("华辰", "宁远"):
        await env.ok("memory.record", {"subject": zhang, "predicate": "works_at", "value": v,
                                       "provenance": "owner_said"})
    other = await env.ok("memory.record", {"subject": zhang, "predicate": "note.爱好",
                                           "value": "钓鱼", "provenance": "owner_said"})
    await env.ok("memory.retract", {"assertion_id": other.data["id"]})
    (c,) = (await env.query("memory.contradictions", {}))["contradictions"]
    with pytest.raises(InvalidRequestError):
        await env.run("memory.reopen_contradiction", {
            "contradiction_id": c["id"],
            "restore": f"{other.data['id']}@{other.data['revision_id']}"})
    assert (await env.mem.ledger.get(A, other.data["id"])).state == "retracted"


async def test_dismissed_fingerprint_cleared_on_forget() -> None:
    """「都对」之后忘掉其中一条：值指纹一并清掉（小问题）。"""
    r = VectorRig()
    a = await r.say("老张", "city", "北京")
    zhang = await r.entity_id("老张")
    await r.say(zhang, "city", "上海")
    assert r.mem.projection is not None
    (c,) = await r.mem.projection.maps.contradictions(r.st.documents, A, {"state": "open"})
    async with r.st.unit_of_work(A) as uow:
        await r.mem.projection.contradictions.dismiss(uow, A, c)
    await r.mem.forget(A, a.id)
    assert all(d.body["dismissed_values"] is None for d in await r.ctrs())
