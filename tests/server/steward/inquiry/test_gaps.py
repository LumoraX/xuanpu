"""「明摆着要查」由代码判（设计稿第 5.2 节）：八条判定每条至少两例，加五个对照例，表驱动。"""

from __future__ import annotations

from typing import Any

import pytest

from server.contexts.steward.inquiry.domain.gaps import GapFacts, judge_gap, signals, subject_of

ROWS: list[tuple[str, dict[str, Any], str, str | None, int]] = [
    # 1. 本轮染了外来内容
    ("帮我查一下云帆科技", {"tainted": True}, "none", None, 1),
    ("王海峰好像是做金融的？", {"tainted": True, "people": ("王海峰",)}, "none", None, 1),
    # 2. 没有要查也没有拿不准
    ("周四去云帆科技谈合作", {}, "none", None, 2),
    ("明天的机票订好了", {}, "none", None, 2),
    # 3. 没有公开可查（私事不在「查」后 10 字以内也算没有）
    ("帮我查一下上次说的那件事", {}, "none", None, 3),
    ("老王好像住院了", {"people": ("老王",)}, "none", None, 3),
    ("老王住院了，你帮我查一下", {"people": ("老王",)}, "none", None, 3),
    ("老周住院了，在哪家医院？", {"people": ("老周",)}, "none", None, 3),
    # 4. 搜索没接
    ("帮我查一下云帆科技", {"search_connected": False}, "no_outside", "lead", 4),
    ("老周好像换工作了", {"search_connected": False, "people": ("老周",)}, "no_outside", "lead",
     4),
    # 5. 主人要查
    ("鼎晟资本的 CEO 是谁", {}, "owner_asked", "now", 5),
    ("帮我查一下老王离婚的官司判了没有", {"people": ("老王",)}, "owner_asked", "now", 5),
    ("北京今天的天气怎么样？", {}, "owner_asked", "now", 5),
    # 6. 拿不准、但记忆里已证实
    ("盛岳资本好像在上海", {"verified_known": True}, "none", None, 6),
    ("老周好像在云帆科技任职", {"verified_known": True, "people": ("老周",)}, "none", None, 6),
    # 7. 拿不准且就在眼前
    ("明天去见的那家公司好像出过事", {}, "gap", "now", 7),
    ("老周好像在盛岳资本任职", {"agenda_mentions": True, "people": ("老周",)}, "gap", "now", 7),
    # 8. 拿不准、不在眼前
    ("盛岳资本好像搬家了", {}, "gap", "lead", 8),
    ("据说汇率要变", {}, "gap", "lead", 8),
    # 对照例（第 5.2 节末尾）
    ("周四去云帆科技谈合作，这家公司我不太清楚，靠谱吗？", {}, "owner_asked", "now", 5),
    ("下周要见一位王总，叫王海峰，好像是做金融的", {"people": ("王海峰",)}, "gap", "now", 7),
    ("听说鼎晟刚换了 CEO？", {}, "owner_asked", "now", 5),
    ("月底回成都的机票帮我盯着点", {}, "owner_asked", "now", 5),
    ("老周好像换工作了", {"people": ("老周",)}, "gap", "lead", 8),
]


@pytest.mark.parametrize(("text", "facts", "kind", "urgency", "rule"), ROWS)
def test_judge_gap_table(text: str, facts: dict[str, Any], kind: str, urgency: str | None,
                         rule: int) -> None:
    """每行一例。"""
    verdict = judge_gap(GapFacts(owner_text=text, **facts))
    assert (verdict.kind, verdict.urgency, verdict.rule) == (kind, urgency, rule)


def test_watch_and_announce() -> None:
    """「盯着」记 watch；没接搜索时主人问了或就在眼前才明说，随口一提只记不说。"""
    assert judge_gap(GapFacts("月底回成都的机票帮我盯着点")).watch
    assert not judge_gap(GapFacts("鼎晟资本的 CEO 是谁")).watch
    assert judge_gap(GapFacts("帮我查一下云帆科技", search_connected=False)).announce
    quiet = judge_gap(GapFacts("老周好像换工作了", people=("老周",), search_connected=False))
    assert not quiet.announce


def test_signals_and_subject() -> None:
    """信号与对象：英文后缀按整词认；对象先取记忆里的组织，再取人，再取像组织名的片段。"""
    assert not signals(GapFacts("since then, include it")).public
    assert signals(GapFacts("Is Acme Inc. reliable?")).public
    assert subject_of(GapFacts("周四去云帆科技谈合作")) == "云帆科技"
    assert subject_of(GapFacts("x", people=("老周",), organizations=("盛岳资本",))) == "盛岳资本"
    assert subject_of(GapFacts("随便聊聊")) == ""
    assert judge_gap(GapFacts("月底回成都的机票帮我盯着点")).outside
    assert not judge_gap(GapFacts("老周好像换工作了", people=("老周",))).outside
