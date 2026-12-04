"""矛盾投影（N5 设计稿 6.1 第 4 条）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from tests.server.memory.relation_map._rig import A, B, Rig

SEPT, TODAY = datetime(2026, 9, 10, tzinfo=UTC), datetime(2026, 12, 2, tzinfo=UTC)


async def _two_companies(r: Rig) -> tuple[str, str]:
    """九月主人说老张在华辰，今天说在宁远（都是主人说的，并存）。"""
    await r.at(SEPT)
    a = await r.say("老张", "works_at", "华辰")
    await r.at(TODAY)
    zhang = await r.entity_id("老张")
    b = await r.say(zhang, "works_at", "宁远")
    return a.id, b.id


async def test_found_once_with_event() -> None:
    """恰好一处在开的矛盾，发一次 ``ContradictionFound``，载荷不带值。"""
    r = Rig()
    a, b = await _two_companies(r)
    found = await r.mem.contradictions(A)
    assert len(found) == 1
    c = found[0]
    assert (c.state, set(c.assertion_ids), set(c.values)) == ("open", {a, b}, {"华辰", "宁远"})
    assert c.subject_name == "老张" and c.id.startswith("ctr_")
    events = r.events("memory.ContradictionFound")
    assert len(events) == 1 and "华辰" not in str(events[0])
    assert await r.mem.contradictions(B) == []


async def test_not_contradictions() -> None:
    """「华辰」与「华辰科技」不算；有效期不交不算；备注谓词不检测。"""
    r = Rig()
    await r.say("老张", "works_at", "华辰")
    zhang = await r.entity_id("老张")
    await r.say(zhang, "works_at", "华辰科技")
    await r.say("老李", "works_at", "华辰", valid_from=datetime(2019, 1, 1, tzinfo=UTC),
                valid_to=datetime(2021, 12, 31, tzinfo=UTC))
    li = await r.entity_id("老李")
    await r.say(li, "works_at", "宁远", valid_from=datetime(2022, 1, 1, tzinfo=UTC))
    await r.say(zhang, "note.爱好", "钓鱼")
    await r.say(zhang, "note.爱好", "爬山")
    assert await r.mem.contradictions(A, state="all") == []
    assert await r.ctrs() == []


async def test_keep_one_then_undo_reopens() -> None:
    """留「宁远」：另一条撤回、矛盾了结并发事件；第 29 天撤回那次撤回 → 矛盾重开。"""
    r = Rig()
    a, b = await _two_companies(r)
    await r.mem.ledger.retract(A, a)
    assert await r.mem.contradictions(A) == []
    (done,) = await r.mem.contradictions(A, state="resolved")
    assert done.kept_assertion_id == b
    assert len(r.events("memory.ContradictionResolved")) == 1
    await r.at(TODAY + timedelta(days=29))
    rec = await r.mem.ledger.get(A, a)
    await r.mem.ledger.restore(A, a, revision_id=rec.current.id, state="active")
    assert [c.state for c in await r.mem.contradictions(A)] == ["open"]


async def test_dismiss_then_third_value_reopens() -> None:
    """主人说「都对」：同样两值不重开；第三个值出现才重开。"""
    r = Rig()
    a, _ = await _two_companies(r)
    assert r.mem.projection is not None
    (c,) = await r.mem.projection.maps.contradictions(r.st.documents, A, {"state": "open"})
    async with r.st.unit_of_work(A) as uow:
        await r.mem.projection.contradictions.dismiss(uow, A, c)
    assert await r.mem.contradictions(A) == []
    await r.mem.correct(A, a, "华辰 ")  # 同一个值换个写法：不重开
    assert await r.mem.contradictions(A) == []
    zhang = await r.entity_id("老张")
    await r.say(zhang, "works_at", "启明资本")
    reopened = await r.mem.contradictions(A)
    assert len(reopened) == 1 and len(reopened[0].assertion_ids) == 3


async def test_forget_strips_ids() -> None:
    """忘掉一条：矛盾了结，投影里（含已了结的）找不到它的 id。"""
    r = Rig()
    a, _ = await _two_companies(r)
    await r.mem.forget(A, a)
    assert await r.mem.contradictions(A) == []
    assert all(a not in d.body["assertion_ids"] for d in await r.ctrs())
