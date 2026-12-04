"""查证聚合的状态机与来源、变化比较（设计稿第 5.1、5.6、5.7 节）。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from server.contexts.steward.inquiry.domain import model as m
from server.contexts.steward.inquiry.domain.sources import (
    agreeing,
    domain_of,
    is_change,
    majority,
    number_of,
)

NOW = datetime(2026, 12, 4, 2, 0, tzinfo=UTC)


def inquiry(state: m.State = "open", **extra: object) -> m.Inquiry:
    """一件查证。"""
    return m.Inquiry(id="inq_1", kind="once", urgency="now", trigger="gap", question="q",
                     subject="云帆科技", aspect="融资", terms=("云帆科技 融资",), state=state,
                     opened_at=NOW, max_searches=3, **extra)  # type: ignore[arg-type]


def finding(key: str | None, url: str) -> m.Finding:
    """一条发现。"""
    return m.Finding("说法", key, None, m.Source("标题", url, domain_of(url), NOW))


def test_state_machine() -> None:
    """open → running → resolved；线索可以复活一次；结束态不再迁移；取消只对未结束的。"""
    done = m.resolve(m.start(inquiry()), findings=(), agreeing=0, searches=1, reads=0, now=NOW)
    assert done.state == "resolved" and done.resolved_at == NOW
    with pytest.raises(m.InvalidTransition):
        m.start(done)
    with pytest.raises(m.InvalidTransition):
        m.cancel(done, NOW)
    lead = m.shelve(inquiry(), "not_urgent")
    alive = m.revive(lead, terms=("x",), trigger="gap", purpose="verification",
                     commission_id=None)
    assert (alive.state, alive.urgency, alive.shelved_reason) == ("open", "now", None)
    with pytest.raises(m.InvalidTransition):
        m.revive(m.shelve(inquiry(), "budget"), terms=(), trigger="gap",
                 purpose="verification", commission_id=None)
    assert m.cancel(lead, NOW).state == "cancelled"
    assert m.pause(m.start(inquiry())).state == "open"
    assert m.fail(inquiry(), NOW).state == "failed"
    assert m.finish_watch(inquiry(), NOW).state == "resolved"
    assert m.new_inquiry_id().startswith("inq_")


def test_finding_is_always_pending_and_truncated() -> None:
    """发现的出处恒为待核实；文字、取值、标题截到上限。"""
    f = m.Finding("字" * 300, "k" * 50, None, m.Source("题" * 100, "https://a.com", "a.com", NOW))
    assert f.provenance == "pending"
    assert (len(f.text), len(f.value_key or ""), len(f.source.title)) == (200, 40, 80)


@pytest.mark.parametrize(("url", "domain"), [
    ("https://www.example.com/a", "example.com"),
    ("https://news.sina.com.cn/x", "sina.com.cn"),
    ("https://a.b.co.uk/", "b.co.uk"),
    ("news.qq.com", "qq.com"),
])
def test_domain_of(url: str, domain: str) -> None:
    """去 www.、按后两段；二级后缀按后三段。"""
    assert domain_of(url) == domain


def test_agreeing_counts_distinct_domains() -> None:
    """同取值不同域名 → 2；同一域名两页 → 1；没有发现 → 0。"""
    assert agreeing([finding("刘建", "https://a.com/1"), finding("刘建", "https://www.b.com/2")]) == 2
    assert agreeing([finding("刘建", "https://a.com/1"), finding("刘建", "https://m.a.com/2")]) == 1
    assert agreeing([finding(None, "https://a.com/1")]) == 1
    assert agreeing([]) == 0


def test_majority_and_number() -> None:
    """多页取出现最多的取值；取值里的第一个数去千分位。"""
    assert majority(["1200", "1100", "1200", None]) == "1200"
    assert majority([None]) is None
    assert number_of("¥1,250 元") == 1250.0 and number_of("没有") is None


def test_is_change_rules() -> None:
    """第一次不算；数值变动超过 5% 才算；越过阈值那一次才算。"""
    assert not is_change("changed", None, None, "1000")
    assert not is_change("changed", None, "1000", "1040")
    assert is_change("changed", None, "1000", "920")
    assert is_change("changed", None, "刘建", "王明")
    assert is_change("below", 900, "1000", "880")
    assert not is_change("below", 900, "880", "870")
    assert is_change("above", 900, "880", "910")
    with pytest.raises(ValueError, match="阈值"):
        is_change("below", None, "1", "2")
