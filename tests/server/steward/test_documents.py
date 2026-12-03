"""``StewardDocuments`` 与 ``StewardExportable``：对话分页、检索隔离、请求幂等、晨报只成一份。"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import anyio
import pytest

from server.contexts.steward.adapters.documents import (
    ConcernRecord,
    PendingEvent,
    StewardDocuments,
)
from server.contexts.steward.adapters.exportable import StewardExportable
from server.contexts.steward.domain.followups import FollowUp
from server.contexts.steward.domain.messages import Message
from server.contexts.steward.domain.soul import ButlerProfile, Soul
from server.kernel.errors import NotFoundError
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import VersionConflict
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.storage.ports import OwnerInventory, Storage

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def msg(i: int | str, text: str = "你好", role: str = "owner") -> Message:
    """造一条消息（n 由适配器分配）。"""
    return Message(id=f"m{i}", role=role, text=text, at=T0 + timedelta(seconds=1),  # type: ignore[arg-type]
                   attachments=(), commission_ids=(), cards=(), label=OWNER_LABEL, n=0)


def make(storage: Storage | None = None) -> tuple[StewardDocuments, Storage]:
    """造适配器与它的内存存储。"""
    st = storage or MemoryStorage()
    return StewardDocuments(lambda: st, clock=lambda: T0), st


async def test_thousand_messages_page_without_duplicates() -> None:
    """写 1000 条，limit=37 用 before 逐页取完：1000 条、id 不重、n 严格为 1..1000。"""
    docs, _ = make()
    for i in range(1, 1001):
        await docs.append_message(A, msg(i))
    pages: list[list[Message]] = []
    before: str | None = None
    while True:
        page = await docs.page(A, before=before, limit=37)
        pages.append(list(page.items))
        if page.next_before is None:
            break
        before = page.next_before
    ordered = [m for page in reversed(pages) for m in page]
    assert len(ordered) == 1000
    assert len({m.id for m in ordered}) == 1000
    assert [m.n for m in ordered] == list(range(1, 1001))


async def test_page_unknown_before_raises() -> None:
    """before 不认识抛 NotFoundError。"""
    docs, _ = make()
    with pytest.raises(NotFoundError):
        await docs.page(A, before="nope", limit=5)


async def test_recent_chronological() -> None:
    """recent 取最近 limit 条，按时间正序。"""
    docs, _ = make()
    for i in range(1, 6):
        await docs.append_message(A, msg(i))
    assert [m.id for m in await docs.recent(A, limit=3)] == ["m3", "m4", "m5"]


async def test_search_isolated_by_owner() -> None:
    """A 写「预算口径要改」，A 搜命中，B 搜为空。"""
    docs, _ = make()
    await docs.append_message(A, msg(1, "预算口径要改"))
    assert [m.id for m in await docs.search(A, "预算口径")] == ["m1"]
    assert await docs.search(B, "预算口径") == []


async def test_events_written_with_message_in_same_transaction() -> None:
    """随消息写的事件落在同一事务里，用消息的标签。"""
    docs, st = make()
    await docs.append_message(
        A, msg(1), events=[PendingEvent("steward.MessageReceived",
                                        {"message_id": "m1", "attachment_count": 0})])
    events = await st.read(A)  # type: ignore[attr-defined]
    assert [e.type for e in events] == ["steward.MessageReceived"]


async def test_claim_request_idempotent() -> None:
    """同一 request_id 调两次：第二次 False、同一条主人消息，文档里只有一条消息。"""
    docs, st = make()
    rec1, m1, first = await docs.claim_request(A, "req1", msg("a"))
    rec2, m2, second = await docs.claim_request(A, "req1", msg("b"))
    assert (first, second) == (True, False)
    assert m1.id == m2.id == "ma"
    assert rec1.request_id == rec2.request_id
    assert len((await st.documents.query(A, "steward.message")).items) == 1


async def test_concurrent_same_request_id_claims_once() -> None:
    """10 个并发认领同一 request_id，恰好一次 True。"""
    docs, st = make()
    results: list[bool] = []

    async def go(i: int) -> None:
        """一次认领。"""
        _, _, won = await docs.claim_request(A, "same", msg(f"c{i}"))
        results.append(won)

    async with anyio.create_task_group() as tg:
        for i in range(10):
            tg.start_soon(go, i)
    assert results.count(True) == 1
    assert len((await st.documents.query(A, "steward.message")).items) == 1


async def test_request_update_and_unfinished() -> None:
    """请求推进到 working、done；unfinished 只列没办完的。"""
    docs, _ = make()
    rec, _, _ = await docs.claim_request(A, "r1", msg(1))
    await docs.claim_request(A, "r2", msg(2))
    working = await docs.update_request(A, rec.__class__(**{**rec.__dict__, "state": "working"}))
    assert {r.request_id for r in await docs.unfinished_requests(A)} == {"r1", "r2"}
    done = await docs.update_request(A, rec.__class__(**{**working.__dict__, "state": "done"}))
    assert done.version == working.version + 1
    assert {r.request_id for r in await docs.unfinished_requests(A)} == {"r2"}
    with pytest.raises(VersionConflict):
        await docs.update_request(A, working)


async def test_brief_once_per_day() -> None:
    """同一天 put_brief 两次，第二次抛 VersionConflict。"""
    docs, _ = make()
    day = date(2026, 12, 1)
    await docs.put_brief(A, day, {"items": []})
    with pytest.raises(VersionConflict):
        await docs.put_brief(A, day, {"items": [1]})
    assert await docs.brief_for(A, day) == {"items": []}
    assert await docs.brief_for(A, date(2026, 12, 2)) is None


async def test_concerns_and_surfaced_since() -> None:
    """关注：新建、按版本改、过滤已打发的、统计冷却期内推过的。"""
    docs, _ = make()
    c = ConcernRecord("k1", "stall", "mat_1", None, "停滞", 0.5, True, False, T0, 0,
                      OWNER_LABEL)
    saved = await docs.put_concern(A, c)
    assert saved.version == 1
    await docs.put_concern(A, ConcernRecord("k2", "deadline", None, None, "到期", 0.8, False,
                                            True, None, 0, OWNER_LABEL))
    assert [x.id for x in await docs.concerns(A)] == ["k1"]
    assert {x.id for x in await docs.concerns(A, include_dismissed=True)} == {"k1", "k2"}
    assert await docs.surfaced_since(A, T0 - timedelta(days=1)) == {"k1"}
    assert await docs.surfaced_since(A, T0 + timedelta(days=1)) == set()
    with pytest.raises(VersionConflict):
        await docs.put_concern(A, c)


async def test_followups_roundtrip() -> None:
    """跟进：写、覆盖、按状态过滤。"""
    docs, _ = make()
    f = FollowUp("f1", "parked", "mat_1", "搁置", T0, None, "active", OWNER_LABEL)
    await docs.put_followup(A, f)
    await docs.put_followup(A, FollowUp("f2", "stall", "mat_2", "停滞", T0, T0, "done",
                                                OWNER_LABEL))
    await docs.put_followup(A, FollowUp("f1", "parked", "mat_1", "搁置", T0, T0, "active",
                                        OWNER_LABEL))
    assert await docs.get_followup(A, "f1") == FollowUp("f1", "parked", "mat_1", "搁置", T0,
                                                        T0, "active", OWNER_LABEL)
    assert [x.id for x in await docs.followups(A, state="active")] == ["f1"]
    assert len(await docs.followups(A)) == 2
    assert await docs.get_followup(B, "f1") is None


async def test_soul_and_profile_versions() -> None:
    """魂与档案：新建、按版本改、删除；版本不符抛。"""
    docs, _ = make()
    assert await docs.get_soul(A) is None
    soul = await docs.put_soul(A, Soul("魂", 0, "owner"), expected_version=None)
    assert soul.version == 1
    again = await docs.put_soul(A, Soul("新魂", 0, "owner"), expected_version=1)
    assert (await docs.get_soul(A)) == again
    with pytest.raises(VersionConflict):
        await docs.put_soul(A, Soul("x", 0, "owner"), expected_version=1)
    await docs.delete_soul(A, expected_version=again.version)
    assert await docs.get_soul(A) is None

    assert await docs.get_profile(A) is None
    p = await docs.put_profile(A, ButlerProfile.initial(), expected_version=None)
    named = await docs.put_profile(
        A, ButlerProfile(**{**p.__dict__, "name": "小圃", "onboarding_started_at": T0,
                            "onboarding_asked": ("name",)}),
        expected_version=p.version)
    got = await docs.get_profile(A)
    assert got == named
    assert got is not None
    assert got.name == "小圃"
    assert got.version == 2


async def test_butler_actor_scope_is_used_as_given() -> None:
    """适配器不换执行者：事件的 actor 就是传进来的作用域的 actor。"""
    docs, st = make()
    butler = A.as_actor(Actor("butler", "butler"))
    await docs.append_message(
        butler, msg(1, role="butler"),
        events=[PendingEvent("steward.ReplySent", {
            "message_id": "m1", "reply_to": None, "card_kinds": [], "asks_owner": False,
            "proactive": False})])
    events = await st.read(A)  # type: ignore[attr-defined]
    assert events[0].actor.kind == "butler"


async def test_erase_removes_conversation_index() -> None:
    """写两条消息后 erase，search 为空；别的主人的索引不动。"""
    docs, st = make()
    await docs.append_message(A, msg(1, "预算口径"))
    await docs.append_message(A, msg(2, "预算也要看"))
    await docs.append_message(B, msg(3, "预算口径"))
    inventory: OwnerInventory = st  # type: ignore[assignment]  # 内存存储同时实现清单
    exportable = StewardExportable(lambda: st, lambda: inventory)
    assert exportable.name == "steward"
    await exportable.erase(A)
    assert await docs.search(A, "预算") == []
    assert len(await docs.search(B, "预算")) == 1
    await exportable.erase(A)  # 可重跑


async def test_concurrent_claims_hit_conflict_path_and_agree() -> None:
    """已认领后布防过期读，10 个并发认领：全都 False、拿到同一条主人消息，冲突路径真的跑过。"""
    from server.contexts.steward.adapters.documents import REQUESTS
    from tests.fakes.race_storage import RaceStorage

    inner = MemoryStorage()
    race = RaceStorage(inner, collection=REQUESTS)
    docs, _ = make(race)  # type: ignore[arg-type]
    _, first, won = await docs.claim_request(A, "same", msg("first"))
    assert won
    race.stale_next_get(None)  # 下一次事务内读请求文档，当作还没人认领
    outcomes: list[tuple[str, bool]] = []

    async def go(i: int) -> None:
        """一次认领。"""
        _, owner, w = await docs.claim_request(A, "same", msg(f"c{i}"))
        outcomes.append((owner.id, w))

    async with anyio.create_task_group() as tg:
        for i in range(10):
            tg.start_soon(go, i)
    assert race.conflicts > 0
    assert [w for _, w in outcomes] == [False] * 10
    assert {oid for oid, _ in outcomes} == {first.id}
    assert len((await inner.documents.query(A, "steward.message")).items) == 1


async def test_concurrent_appends_retry_counter() -> None:
    """序号计数器读到过期值：并发追加仍得 n == 1..4，且至少重试过一次。"""
    from server.contexts.steward.adapters.documents import COUNTER
    from tests.fakes.race_storage import RaceStorage

    inner = MemoryStorage()
    race = RaceStorage(inner, collection=COUNTER)
    docs, _ = make(race)  # type: ignore[arg-type]
    await docs.append_message(A, msg(1))
    stale = await inner.documents.get(A, COUNTER, "messages")
    await docs.append_message(A, msg(2))
    race.stale_next_get(stale)
    async with anyio.create_task_group() as tg:
        tg.start_soon(docs.append_message, A, msg(3))
        tg.start_soon(docs.append_message, A, msg(4))
    assert race.conflicts >= 1
    ns = sorted(m.n for m in await docs.recent(A, limit=10))
    assert ns == [1, 2, 3, 4]


async def test_stale_request_version_fails_without_retry() -> None:
    """append_message 带过期的请求版本：第一次就抛 VersionConflict，不当序号争用重试。"""
    from dataclasses import replace

    from server.contexts.steward.adapters.documents import REQUESTS
    from tests.fakes.race_storage import RaceStorage

    inner = MemoryStorage()
    race = RaceStorage(inner, collection=REQUESTS)
    docs, _ = make(race)  # type: ignore[arg-type]
    rec, _, _ = await docs.claim_request(A, "r", msg(1))
    await docs.update_request(A, replace(rec, state="working"))
    race.conflicts = 0
    with pytest.raises(VersionConflict) as err:
        await docs.append_message(A, msg(2), request=replace(rec, state="done"))
    assert race.conflicts == 1
    assert "争用过多" not in str(err.value)
    assert len((await inner.documents.query(A, "steward.message")).items) == 1


async def test_labels_kept_for_concern_followup_brief() -> None:
    """put_concern / put_followup / put_brief 的 label 落在文档与事件上。"""
    from server.kernel.scope import Compartment, Label

    ext = Label(Compartment.private(), "external")
    docs, st = make()
    await docs.put_concern(A, ConcernRecord("k", "stall", None, None, "s", 0.5, False, False,
                                            None, 0, ext))
    await docs.put_followup(A, FollowUp("f", "parked", "r", "x", T0, None, "active", ext))
    assert (await docs.get_followup(A, "f")).label == ext  # type: ignore[union-attr]
    assert (await docs.get_concern(A, "k")).label == ext  # type: ignore[union-attr]
    await docs.put_brief(A, date(2026, 12, 1), {"x": 1}, label=ext,
                         events=[PendingEvent("steward.BriefComposed", {
                             "brief_id": "b", "item_refs": [], "outcome": "empty"})])
    for coll, id in (("steward.concern", "k"), ("steward.followup", "f"),
                     ("steward.brief", "2026-12-01")):
        doc = await st.documents.get(A, coll, id)
        assert doc is not None
        assert doc.label == ext
    assert (await st.read(A))[0].label == ext  # type: ignore[attr-defined]
