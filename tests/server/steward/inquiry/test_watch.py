"""持续查证「盯着」（设计稿第 5.6 节）：基线不出声、没变化不出声、有变化恰好回报一次、重投只查一次、
搜索连续用不了说一次、到期不出声、预算不放行跳过这一天。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from server.contexts.steward.adapters.documents import StewardDocuments
from server.kernel.connectors.web import WebReader
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import OWNER_LABEL
from tests.server.steward.inquiry.composed import BUTLER, NOW, OWNER, World, composed, page

U = "https://flights.example.com/ctu"
DAY = timedelta(days=1).total_seconds()


async def watching(**extra: Any) -> tuple[World, str]:
    """管家开一条盯着（机票价格，取值变了才算）。"""
    w = await composed(results={"成都 机票": [U]}, pages={U: page(U, "最低 1000 元|1000")})
    await w.permit(owner_text="月底回成都的机票帮我盯着点")
    out = await w.open({"question": "月底回成都的机票", "subject": "", "aspect": "价格",
                        "kind": "watch", "terms": ["北京 成都 机票 张三"], **extra}, scope=BUTLER)
    return w, str(out.data["id"])


def set_price(w: World, text: str) -> None:
    """改那一页的正文。"""
    reader: Any = w.composer.port(WebReader)
    reader._pages[U] = page(U, text)


async def messages(w: World) -> list[Any]:
    """管家写进对话的消息。"""
    docs = StewardDocuments(lambda: w.storage, clock=lambda: NOW)
    return [m for m in await docs.recent(OWNER, limit=50) if m.role == "butler"]


async def view(w: World, iid: str) -> dict[str, Any]:
    """一件查证。"""
    return dict((await w.bus.query(OWNER, "inquiry.list", {"id": iid}))["inquiries"][0])


async def test_quiet_until_price_moves() -> None:
    """第 1–3 天同价：0 通知、0 消息、0 事件；第 4 天降 8%：恰好 1 条通知、1 条消息、1 条记忆。"""
    w, iid = await watching()
    for _ in range(3):
        await w.advance(DAY)
    assert w.sent() == [] and await messages(w) == []
    assert await w.events("steward.InquiryProgressed") == []
    assert len(w.search.queries) <= 3 * 3
    set_price(w, "最低 920 元|920")
    await w.advance(DAY)
    assert len(w.sent()) == 1 and w.sent()[0].urgency == "digest"
    assert len(await messages(w)) == 1 and len(w.memory.records) == 1
    payload, labels, _ = w.memory.records[0]
    assert payload["provenance"] == "pending" and payload["source_ref"] == U
    assert any(lab.trust == "external" for lab in labels)
    assert [e.payload["step"] for e in await w.events("steward.InquiryProgressed")] == ["read"]
    v = await view(w, iid)
    assert (v["state"], v["watch"]["checks"], v["watch"]["changes"]) == ("open", 4, 1)
    timers = await w.scheduler.pending(OWNER, topic="steward.inquiry.watch")
    assert len(timers) == 1


async def test_terms_scrubbed_at_open() -> None:
    """管家开的盯着没有主人原话可依：主人自己的名字之类在开的时候就删掉，出网的查询不带。"""
    w = await composed(results={"成都 机票": [U]}, pages={U: page(U, "最低 1000 元|1000")})
    profiles: Any = w.composer.port(OwnerProfiles)
    profiles.set("own_a", display_name="张三")
    await w.permit(owner_text="月底回成都的机票帮我盯着点")
    await w.open({"question": "机票", "kind": "watch", "terms": ["北京 成都 机票 张三"]},
                 scope=BUTLER)
    await w.advance(DAY)
    assert w.search.queries == ["北京 成都 机票"]


async def test_redelivered_timer_checks_once() -> None:
    """同一定时投两次只查一次。"""
    w, _ = await watching()
    timer = (await w.scheduler.pending(OWNER, topic="steward.inquiry.watch"))[0]
    await w.clock.advance(DAY)
    await w.idle()
    before = len(w.search.queries)
    async with w.storage.unit_of_work(OWNER) as uow:
        uow.events.append("workflow.TimerFired", {"key": timer.key, "topic": timer.topic,
                                                  "payload": dict(timer.payload),
                                                  "late_by_seconds": 0.0}, label=OWNER_LABEL)
    await w.idle()
    assert len(w.search.queries) == before


async def test_search_unavailable_three_days_says_once() -> None:
    """连续 3 天搜索用不了：恰好说一次并搁下；之后不再查。"""
    w, iid = await watching()
    w.search.unavailable = True
    for _ in range(5):
        await w.advance(DAY)
    msgs = await messages(w)
    assert len(msgs) == 1 and "搜索用不了" in msgs[0].text
    assert (await view(w, iid))["state"] == "shelved"


async def test_until_resolves_quietly() -> None:
    """到期转 resolved，不出声；看得到查了几次。"""
    w, iid = await watching(until=(NOW + timedelta(days=2, hours=1)).isoformat())
    for _ in range(4):
        await w.advance(DAY)
    v = await view(w, iid)
    assert v["state"] == "resolved" and v["watch"]["checks"] == 2
    assert w.sent() == [] and await messages(w) == []


async def test_near_cap_skips_day_and_reschedules() -> None:
    """快到用量上限：这一天不搜，照常排下一次。"""
    w, iid = await watching()
    w.budget.current = "near_cap"
    await w.advance(DAY)
    assert w.search.queries == []
    assert len(await w.scheduler.pending(OWNER, topic="steward.inquiry.watch")) == 1
    w.budget.current = "normal"
    await w.advance(DAY)
    assert w.search.queries


async def test_below_threshold_interrupts() -> None:
    """低于阈值那一次：通知是 interrupt。"""
    w, _ = await watching(watch_rule={"kind": "below", "threshold": 950})
    await w.advance(DAY)
    set_price(w, "最低 900 元|900")
    await w.advance(DAY)
    assert [n.urgency for n in w.sent()] == ["interrupt"]
