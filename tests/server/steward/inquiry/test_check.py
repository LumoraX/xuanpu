"""快查核心（设计稿第 5.3、5.4、5.7 节），经「更多」开的后台查证跑：预算、超时、待核实、两处一致。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import anyio

from server.contexts.steward.adapters.documents import StewardDocuments
from server.kernel.connectors.web import WebReader, WebReadRefused
from server.kernel.models.ports import UsagePurpose
from tests.server.steward.inquiry.composed import NOW, OWNER, World, composed, page

if TYPE_CHECKING:
    from server.kernel.connectors.sources import Observation
    from server.kernel.scope import Label, Scope


def urls(prefix: str, n: int) -> list[str]:
    """n 个网址。"""
    return [f"https://{prefix}{i}.com/a" for i in range(n)]


async def views(w: World) -> list[dict[str, Any]]:
    """主人 A 的全部查证。"""
    return list((await w.bus.query(OWNER, "inquiry.list", {}))["inquiries"])


async def butler_messages(w: World) -> list[Any]:
    """管家写进对话的消息。"""
    docs = StewardDocuments(lambda: w.storage, clock=lambda: NOW)
    return [m for m in await docs.recent(OWNER, limit=50) if m.role == "butler"]


async def test_limits_three_searches_five_reads() -> None:
    """一次查证：搜 ≤ 3 次（超上限的词不搜）、读 ≤ 5 页、抽取 ≤ 5 次。"""
    found = {"a": urls("a", 3), "b": urls("b", 3), "c": urls("c", 3)}
    pages = {u: page(u, f"说法{u}|k") for us in found.values() for u in us}
    w = await composed(results=found, pages=pages, segment={"max_searches": 2})
    await w.open({"question": "查", "terms": ["a 词", "b 词", "c 词"]})
    assert w.search.queries == ["a 词", "b 词"]
    reader: Any = w.composer.port(WebReader)
    assert len(reader.reads) == 5 and len(w.model.calls) == 5
    assert all(p == UsagePurpose.VERIFICATION for _, p, _ in w.model.calls)
    view = (await views(w))[0]
    assert (view["state"], view["searches_used"], view["max_searches"]) == ("resolved", 2, 2)


async def test_records_pending_with_source_and_never_confirms() -> None:
    """每条结果一次 memory.record：待核实、观测、出处是网址、外部标签；memory.confirm 0 次。"""
    u1, u2 = "https://www.a.com/1", "https://news.b.com.cn/2"
    w = await composed(results={"鼎晟": [u1, u2]},
                       pages={u1: page(u1, "新任 CEO 王明|王明"), u2: page(u2, "王明出任 CEO|王明")})
    await w.open({"question": "鼎晟换没换 CEO", "subject": "鼎晟资本", "aspect": "CEO",
                  "terms": ["鼎晟 CEO"]})
    assert len(w.memory.records) == 2
    for payload, labels, actor in w.memory.records:
        assert payload["provenance"] == "pending" and payload["source_kind"] == "observation"
        assert payload["source_ref"] in (u1, u2) and payload["subject_kind"] == "organization"
        assert any(lab.trust == "external" for lab in labels) and actor == "butler"
    assert w.memory.confirms == []
    view = (await views(w))[0]
    assert view["agreeing_sources"] == 2
    assert all(f["provenance"] == "pending" for f in view["findings"])
    msgs = await butler_messages(w)
    assert len(msgs) == 1 and "两处说法一致" in msgs[0].text and "待核实" in msgs[0].text
    card = msgs[0].cards[0]
    assert card.agreeing_sources == 2 and len(card.findings) == 2
    assert msgs[0].label.trust == "external" and not msgs[0].proactive
    sent = w.sent()
    assert len(sent) == 1 and sent[0].urgency == "digest" and not sent[0].proactive
    resolved = await w.events("steward.InquiryResolved")
    assert resolved[0].payload["assertion_ids"] == ["mem_1", "mem_2"]


async def test_same_domain_counts_once() -> None:
    """同一域名两页只算一处。"""
    u1, u2 = "https://a.com/1", "https://m.a.com/2"
    w = await composed(results={"x": [u1, u2]}, pages={u1: page(u1, "甲|1"), u2: page(u2, "乙|1")})
    await w.open({"question": "x", "terms": ["x 词"]})
    assert (await views(w))[0]["agreeing_sources"] == 1


async def test_refused_bad_and_irrelevant_pages_skipped() -> None:
    """读网页被拒跳过；抽取不合约定丢掉这一页；不相关的不记。"""
    us = urls("p", 3)
    w = await composed(results={"x": us}, pages={
        us[0]: WebReadRefused("needs_script"), us[1]: page(us[1], "BAD"),
        us[2]: page(us[2], "-")})
    await w.open({"question": "x", "terms": ["x 词"]})
    view = (await views(w))[0]
    assert view["state"] == "resolved" and view["findings"] == []
    assert w.memory.records == []
    assert "没查到能用的" in (await butler_messages(w))[0].text


async def test_without_reader_uses_search_snippets() -> None:
    """读网页没接（N7 之前）：用搜索结果的摘要当这一页。"""
    w = await composed(results={"x": ["https://a.com/1"]}, reader=False)
    await w.open({"question": "x", "terms": ["x 词"]})
    assert len(w.model.calls) == 1 and (await views(w))[0]["state"] == "resolved"


class SlowReader:
    """第一页很快，之后每页都要很久。"""

    def __init__(self) -> None:
        """记下读过的。"""
        self.reads: list[str] = []

    async def read(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                   labels: Any = None) -> Observation:
        """读一页。"""
        self.reads.append(url)
        if len(self.reads) > 1:
            await anyio.sleep(5)
        return page(url, "说法|1")


async def test_timeout_finishes_with_what_it_has() -> None:
    """到时取消没读完的，用已抽出来的收尾。"""
    us = urls("t", 3)
    w = await composed(results={"x": us}, segment={"background_timeout_seconds": 0.2})
    w.composer._ports[WebReader] = SlowReader()  # 换上慢的读网页器
    with anyio.fail_after(3):
        await w.open({"question": "x", "terms": ["x 词"]})
    view = (await views(w))[0]
    assert view["state"] == "resolved" and len(view["findings"]) == 1


async def test_near_cap_owner_form_not_searched() -> None:
    """快到用量上限：「更多」开的查证不搜，记成 shelved(budget) 并照实说一句。"""
    w = await composed(results={"x": urls("x", 1)})
    w.budget.current = "near_cap"
    await w.open({"question": "x", "terms": ["x 词"]})
    assert w.search.queries == []
    assert (await views(w))[0]["state"] == "shelved"
    assert "用量上限" in (await butler_messages(w))[0].text


async def test_search_unavailable_shelved() -> None:
    """搜索用不了且什么都没查到：shelved(search_unavailable)。"""
    w = await composed(results={"x": urls("x", 1)})
    w.search.unavailable = True
    await w.open({"question": "x", "terms": ["x 词"]})
    assert [e.payload["reason"] for e in await w.events("steward.InquiryShelved")] == \
        ["search_unavailable"]


def _labels(labels: tuple[Label, ...]) -> set[str]:
    """标签的可信度。"""
    return {lab.trust for lab in labels}


async def test_search_labels_are_owner() -> None:
    """后台查证出网时如实带主人的标签（搜索词出自主人填的表）。"""
    w = await composed(results={"x": []})
    await w.open({"question": "x", "terms": ["x 词"]})
    assert [_labels(ls) for ls in w.search.labels] == [{"owner"}]
