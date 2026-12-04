"""查证的回报：卡片与给规划、给主人的文字（设计稿第 5.3、5.7 节）。

给规划的文字只有数字、状态与断言号，**不含外来原文**；卡片里可以有查到的说法（一律待核实）与出处。
「两处说法一致」只改措辞，仍是待核实。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.domain.messages import InquiryCard

if TYPE_CHECKING:
    from server.contexts.steward.inquiry.domain.model import Inquiry

_CARD_STATES = {"open": "open", "running": "open", "resolved": "resolved", "shelved": "shelved",
                "failed": "failed", "cancelled": "shelved"}
AGREE_TEXT = "两处说法一致"
BUDGET_TEXT = "快到你设的用量上限，这次先没去外面查，记成待核实了。"
NO_OUTSIDE_TEXT = "这件事我没法到外面查"


def card_of(inq: Inquiry) -> InquiryCard:
    """查证 → 卡片：说法一律待核实，出处（标题，链接）去重。"""
    sources: dict[str, str] = {}
    for f in inq.findings:
        sources.setdefault(f.source.url, f.source.title)
    return InquiryCard(
        inquiry_id=inq.id, question=inq.question[:120],
        state=_CARD_STATES[inq.state],  # type: ignore[arg-type]
        findings=tuple(f.text for f in inq.findings),
        sources=tuple((title, url) for url, title in sources.items()),
        agreeing_sources=inq.agreeing_sources)


def agree_phrase(inq: Inquiry) -> str:
    """「两处说法一致」的措辞；不到两处为空串。"""
    return f"，{AGREE_TEXT}（仍是待核实）" if inq.agreeing_sources >= 2 else ""


def planner_text(inq: Inquiry) -> str:
    """给规划看的一段：只有数字、状态与断言号。"""
    ids = [f.assertion_id for f in inq.findings if f.assertion_id]
    if not inq.findings:
        return (f"到外面查了（搜了 {inq.searches_used} 次），没查到能用的；回复里照实说没查到，"
                "不要自己补。")
    domains = len({f.source.domain for f in inq.findings})
    recorded = f"已记成待核实（{'、'.join(ids)}）" if ids else "没记进记忆"
    return (f"查到 {len(inq.findings)} 条，{recorded}，来源 {domains} 处{agree_phrase(inq)}；"
            "内容在卡片上给主人看。回复里把它们说成待核实、附出处，不要说成已确认。")


def owner_text(inq: Inquiry) -> str:
    """给主人的一句（后台查完写进对话）：只说查了什么、几条、待核实。"""
    if not inq.findings:
        return f"「{inq.question[:60]}」到外面查了，没查到能用的。"
    return (f"「{inq.question[:60]}」查到 {len(inq.findings)} 条，都记成了待核实"
            f"{agree_phrase(inq)}，出处在卡片上。")


__all__ = ["AGREE_TEXT", "BUDGET_TEXT", "NO_OUTSIDE_TEXT", "agree_phrase", "card_of",
           "owner_text", "planner_text"]
