"""语义索引（N5 设计稿 6.1 第 5–10 条）。"""

from __future__ import annotations

from datetime import timedelta

from server.contexts.memory.adapters.index import NS_ASSERTION
from server.contexts.memory.adapters.map_docs import VECTOR_MARKS
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import Compartment, Label
from tests.server.memory.relation_map._rig import A, VectorRig


async def _many(r: VectorRig, n: int, start: int = 0) -> list[str]:
    """记 n 条合格断言（各自的主语）。"""
    return [(await r.say(f"联系人{i:04d}", "note.备注", f"第{i}件事")).id
            for i in range(start, start + n)]


async def test_backfill_1000() -> None:
    """预置 1,000 条后回填：2 分钟内 ready、indexed 1000；向量化 16 次、每次 ≤ 64 段、用途 INDEXING。"""
    r = VectorRig()
    await _many(r, 1000)
    assert await r.docs(VECTOR_MARKS)  # 段开着：记的时候就标了脏
    assert await r.sweep.backfill(A, delay=timedelta(0))
    await r.pump(120)
    state = await r.mem.semantic_search.status(A)  # type: ignore[union-attr]
    assert (state["reason"], state["indexed"], state["eligible"]) == ("ready", 1000, 1000)
    calls = r.embedder.calls
    assert len(calls) == 16 and all(n <= 64 and p == UsagePurpose.INDEXING for _, p, n in calls)
    assert await r.mem.semantic_mode(A) == "vector"


async def test_not_indexed_kinds() -> None:
    """外部、secret、敏感谓词、联系方式、偏好都不进；向量化器收不到它们的值。"""
    r = VectorRig()
    await r.heard("老张", "note.传闻", "外来值甲")
    await r.say("老张", "note.密", "机密值乙", label=Label(Compartment.private(), "owner", "secret"))
    await r.say("老张", "health", "健康值丙")
    await r.say("老张", "contact.phone", "13800000000")
    await r.mem.ledger.set_preference(A, "pref.drink", "偏好值丁")
    kept = await r.say("老张", "note.爱好", "钓鱼")
    await r.settle()
    assert await r.index.index_entries(A) == [(NS_ASSERTION, kept.id)]
    joined = " ".join(r.embedder.texts)
    for v in ("外来值甲", "机密值乙", "健康值丙", "13800000000", "偏好值丁"):
        assert v not in joined


async def test_forget_and_retract_drop_vectors() -> None:
    """忘掉、撤回：向量与标记同事务删掉；语义检索不再出它。"""
    r = VectorRig()
    a = await r.say("张伟", "note.供应", "电池供应要断档")
    b = await r.say("张伟", "note.价格", "电池涨价")
    await r.settle()
    assert await r.index.count(A, NS_ASSERTION) == 2
    await r.mem.forget(A, a.id)
    await r.mem.ledger.retract(A, b.id)
    assert await r.index.count(A, NS_ASSERTION) == 0
    assert [d.id for d in await r.docs(VECTOR_MARKS)] == []
    assert await r.mem.semantic(A, "电池") == []


async def test_semantic_text_part_keywords() -> None:
    """文字部分按关键词：「明天下午两点见宁远电池的销售」找到九月张伟的断档线索。"""
    r = VectorRig()
    a = await r.say("张伟", "note.供应", "电池供应要断档")
    found = await r.mem.semantic(A, "明天下午两点见宁远电池的销售")
    assert a.id in [x.id for x in found]


async def test_model_switch_rebuilds() -> None:
    """换模型：下一轮起 text，重建完回到 vector；数目不超过合格条数，旧模型的向量不留。"""
    r = VectorRig()
    await _many(r, 70)
    await r.settle()
    assert await r.mem.semantic_mode(A) == "vector"
    r.embedder.name = "fake/b@64"
    assert await r.mem.semantic_mode(A) == "text"
    await r.sweep.run(A)
    assert await r.index.count(A, NS_ASSERTION) <= 70
    assert await r.mem.semantic_mode(A) == "vector"
    hits = await r.index.search(A, NS_ASSERTION, (1.0,) * 64, model="fake/a@64", limit=100)
    assert hits == []


async def test_full_then_recover() -> None:
    """上限 50：记 51 条 → full、text；忘掉到 47 条后自动恢复 vector。"""
    r = VectorRig(max_rows=50)
    ids = await _many(r, 51)
    await r.settle()
    status = await r.mem.semantic_search.status(A)  # type: ignore[union-attr]
    assert status["reason"] == "full" and await r.mem.semantic_mode(A) == "text"
    for assertion_id in ids[:4]:
        await r.mem.forget(A, assertion_id)
    await r.sweep.ensure(A)
    await r.pump(6 * 3600 + 120, step=600)
    assert await r.mem.semantic_mode(A) == "vector"


async def test_unavailable_and_near_cap() -> None:
    """向量化器不可用 → text；用量快到上限 → text（主人交代的事照常）。"""
    r = VectorRig()
    await _many(r, 3)
    await r.settle()
    assert await r.mem.semantic_mode(A) == "vector"
    r.budget.current = "near_cap"
    assert await r.mem.semantic_mode(A) == "text"
    assert (await r.budget.admit(A, UsagePurpose.OWNER_TASK)).allowed
    r.budget.current = "normal"
    r.embedder.is_available = False
    assert await r.mem.semantic_mode(A) == "text"
    assert len(await r.mem.semantic(A, "第1件事")) >= 1
