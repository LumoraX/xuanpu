"""查证的命令与查询（设计稿第 4 节、第 5.3–5.6 节）：开、搁下、上限、取消、列表、隔离。"""

from __future__ import annotations

from datetime import timedelta

import pytest

from server.contexts.steward.inquiry.forms import TooManyWatches
from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.server.steward.inquiry.composed import BUTLER, NOW, OTHER, OWNER, TOKEN, composed

LEAD = {"question": "老周好像换工作了", "subject": "老周", "kind": "once", "urgency": "lead"}


async def test_lead_is_shelved_quietly() -> None:
    """线索：shelved(not_urgent)，只发 InquiryShelved，不发 InquiryOpened，不搜。"""
    w = await composed()
    out = await w.open({**LEAD, "trigger": "gap"}, scope=BUTLER)
    assert out.ok and out.data["state"] == "shelved"
    assert [e.payload["reason"] for e in await w.events("steward.InquiryShelved")] == \
        ["not_urgent"]
    assert await w.events("steward.InquiryOpened") == []
    assert w.search.queries == []


async def test_butler_once_now_must_be_inline() -> None:
    """没有本轮的出网许可（代码判过该查才有）一律拒；有许可也只能由扩展当轮跑；只许查一次的许可开不了盯着。"""
    w = await composed()
    with pytest.raises(InvalidRequestError, match="不该到外面查"):
        await w.open({"question": "云帆科技靠谱吗", "terms": ["云帆科技"], "inline": TOKEN},
                     scope=BUTLER)
    await w.permit(watch=False)
    with pytest.raises(InvalidRequestError, match="inquiry_check"):
        await w.open({"question": "云帆科技靠谱吗", "terms": ["云帆科技"]}, scope=BUTLER)
    with pytest.raises(InvalidRequestError, match="不该到外面查"):
        await w.open({"question": "机票", "kind": "watch", "terms": ["机票"]}, scope=BUTLER)


async def test_tainted_refused() -> None:
    """碰过外来内容的不开。"""
    w = await composed()
    with pytest.raises(PermissionDeniedError):
        await w.open({**LEAD}, scope=BUTLER, labels=(OWNER_LABEL, EXTERNAL_LABEL))


async def test_no_outside_when_search_missing() -> None:
    """搜索没接：管家当轮要查的记成 shelved(no_outside)。"""
    w = await composed(search=False)
    out = await w.open({"question": "云帆科技靠谱吗", "terms": ["云帆科技"], "inline": TOKEN,
                        "trigger": "owner_asked"}, scope=BUTLER)
    assert out.data["state"] == "shelved"
    assert [e.payload["reason"] for e in await w.events("steward.InquiryShelved")] == \
        ["no_outside"]


async def test_sixth_gap_today_shelved_for_budget() -> None:
    """明摆着要查的当天第 6 件：shelved(budget)，不发 InquiryOpened。"""
    w = await composed()
    await w.permit()
    states = []
    for i in range(6):
        out = await w.open({"question": f"盛岳资本{i}", "terms": ["盛岳资本"], "inline": TOKEN,
                            "trigger": "gap"}, scope=BUTLER)
        states.append(out.data["state"])
    assert states == ["open"] * 5 + ["shelved"]
    assert len(await w.events("steward.InquiryOpened")) == 5


async def test_eleventh_watch_refused_and_timer_scheduled() -> None:
    """第 11 条盯着抛 too_many_watches；每条排一个 24 小时后的定时；until 最长 90 天。"""
    w = await composed()
    await w.permit()
    for i in range(10):
        out = await w.open({"question": f"机票{i}", "kind": "watch", "terms": ["成都 机票"]},
                           scope=BUTLER)
        assert out.ok and out.data["watch"]["checks"] == 0
    with pytest.raises(TooManyWatches) as info:
        await w.open({"question": "第十一条", "kind": "watch"}, scope=BUTLER)
    assert info.value.code == "too_many_watches"
    timers = await w.scheduler.pending(OWNER, topic="steward.inquiry.watch")
    assert len(timers) == 10 and all(t.at == NOW + timedelta(hours=24) for t in timers)
    await w.bus.dispatch(OWNER, "inquiry.cancel", {"inquiry_id": out.data["id"]})
    with pytest.raises(InvalidRequestError, match="90"):
        await w.open({"question": "x", "kind": "watch",
                      "until": (NOW + timedelta(days=91)).isoformat()}, scope=BUTLER)


async def test_owner_form_terms_are_owner_words() -> None:
    """主人在「更多」里开的：他填的问题与搜索词就是原话，填了谁就查谁（主人就是要查这个）。"""
    w = await composed(results={"鼎晟资本": []})
    out = await w.open({"question": "鼎晟资本的老陈换没换", "terms": ["鼎晟资本 老陈"]})
    assert out.ok and out.data["state"] == "open"
    assert w.search.queries == ["鼎晟资本 老陈"]


async def test_cancel_owner_only_and_stops_watch() -> None:
    """取消只许主人（处理函数自查）；撤掉盯着的定时；发 InquiryShelved(cancelled)。"""
    w = await composed()
    await w.permit()
    opened = await w.open({"question": "机票", "kind": "watch", "terms": ["成都 机票"]},
                          scope=BUTLER)
    iid = opened.data["id"]
    with pytest.raises(PermissionDeniedError):
        await w.bus.dispatch(BUTLER, "inquiry.cancel", {"inquiry_id": iid},
                             labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED)
    done = await w.bus.dispatch(OWNER, "inquiry.cancel", {"inquiry_id": iid})
    assert done.ok and done.data["state"] == "cancelled"
    assert await w.scheduler.pending(OWNER, topic="steward.inquiry.watch") == []
    assert [e.payload["reason"] for e in await w.events("steward.InquiryShelved")] == \
        ["cancelled"]


async def test_list_and_isolation() -> None:
    """列表按状态；两位主人互不可见，按 id 取别人的是 inquiry_not_found。"""
    w = await composed()
    await w.permit()
    lead = await w.open({**LEAD, "trigger": "gap"}, scope=BUTLER)
    await w.open({"question": "机票", "kind": "watch", "terms": ["机票"]}, scope=BUTLER)
    mine = await w.bus.query(OWNER, "inquiry.list", {"state": "shelved"})
    assert [i["id"] for i in mine["inquiries"]] == [lead.data["id"]]
    assert len((await w.bus.query(OWNER, "inquiry.list", {}))["inquiries"]) == 2
    view = (await w.bus.query(OWNER, "inquiry.list", {"id": lead.data["id"]}))["inquiries"][0]
    assert set(view) >= {"id", "question", "kind", "urgency", "state", "findings",
                         "agreeing_sources", "searches_used", "max_searches", "opened_at",
                         "resolved_at", "next_check_at", "commission_id"}
    assert (await w.bus.query(OTHER, "inquiry.list", {}))["inquiries"] == []
    with pytest.raises(NotFoundError) as info:
        await w.bus.query(OTHER, "inquiry.list", {"id": lead.data["id"]})
    assert info.value.code == "inquiry_not_found"


async def test_revive_lead_does_not_open_new() -> None:
    """from_lead：原线索转 open，不另开一件。"""
    w = await composed()
    await w.permit()
    lead = await w.open({**LEAD, "trigger": "gap"}, scope=BUTLER)
    out = await w.open({"question": "老周在哪任职", "terms": ["老周 任职"], "inline": TOKEN,
                        "trigger": "gap", "from_lead": lead.data["id"]}, scope=BUTLER)
    assert out.data["id"] == lead.data["id"] and out.data["state"] == "open"
    assert len((await w.bus.query(OWNER, "inquiry.list", {}))["inquiries"]) == 1


async def test_catalog_cannot_fake_inline_or_revive() -> None:
    """令牌不对的 inline、经目录接线索（不带令牌、或当成线索）一律拒；until 要带时区（全分支评审 2、6）。"""
    w = await composed()
    await w.permit()
    with pytest.raises(InvalidRequestError, match="inquiry_check"):
        await w.open({"question": "q", "terms": ["云帆科技"], "inline": "guess"}, scope=BUTLER)
    lead = await w.open({**LEAD, "trigger": "gap"}, scope=BUTLER)
    for extra in ({"urgency": "lead"}, {}):
        with pytest.raises(InvalidRequestError):
            await w.open({"question": "q", "terms": ["老周"], "from_lead": lead.data["id"],
                          **extra}, scope=BUTLER)
    naive = await w.open({"question": "机票", "kind": "watch", "until": "2026-12-30T00:00:00"},
                         scope=BUTLER)
    assert not naive.ok and "时区" in (naive.reason or "")
