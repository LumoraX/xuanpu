"""「明摆着要查」由代码判（设计稿第 5.2 节）：``judge_gap``。

先从主人原话算四个信号（要查 ASK、拿不准 DOUBT、公开可查 PUBLIC、眼前 ANCHOR）与私事 PRIVATE，再按八条
判定自上而下取第一条。关键词表都放在这里一处（风险第 1 条：漏判、误判由评测量，再加词；不交给模型判）。
原话里的词按 ``said_in`` 同样的归一比较；问句结尾看原样的末尾标点。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from server.contexts.steward.domain.search_terms import PRIVATE_TOPICS, asked_for, fold

ASK_WORDS = ("查一下", "查查", "帮我查", "搜一下", "核实", "打听", "了解一下", "盯着", "盯一下",
             "留意", "关注一下")
QUESTION_WORDS = ("是谁", "是什么", "多少", "哪家", "有没有", "换没换")
QUESTION_ENDS = ("？", "?", "吗", "呢")
WATCH_WORDS = ("盯", "留意", "关注", "有变化")
DOUBT_WORDS = ("不确定", "好像", "似乎", "不太清楚", "不清楚", "不知道", "听说", "据说", "是不是",
               "靠谱吗", "可信吗", "真的吗")
ORG_SUFFIXES = ("公司", "科技", "集团", "资本", "基金", "银行", "证券", "大学", "医院", "事务所",
                "研究院", "有限", "股份")
_ORG_LATIN = re.compile(r"\b(?:Inc|Ltd|LLC|Corp)\b\.?")
"""英文的组织后缀按整词认（免得 since、include 之类误判）。"""
HEALTH_PLACES = ("医院",)
"""问人的私事时不算公开可查的组织后缀。"""
PUBLIC_WORDS = ("机票", "航班", "高铁", "价格", "股价", "汇率", "天气", "政策", "新规", "新闻", "融资",
                "上市", "CEO", "董事长", "官网")
PERSON_FACETS = ("任职", "在哪家", "做什么的", "做金融", "职位", "头衔", "工作")
"""人加公开的一面（「工作」是第 5.2 节对照例「老周好像换工作了」要求的加词）。"""
ANCHOR_WORDS = ("今天", "明天", "后天", "今晚", "这周", "本周", "下周", "月底", "月初",
                *(f"{p}{d}" for p in ("周", "星期") for d in "一二三四五六日天"))
_DAY_OF_MONTH = re.compile(r"[0-9一二三四五六七八九十]{1,3}[号日]")
_ORG_NAME = re.compile(r"([一-鿿A-Za-z0-9]{0,2})(" + "|".join(ORG_SUFFIXES) + ")")

Verdict = Literal["none", "no_outside", "owner_asked", "gap"]


@dataclass(frozen=True)
class GapFacts:
    """判定的输入（扩展从本轮、记忆、日程与组合根取来）。

    Attributes:
        owner_text: 主人原话。
        people: 领会出的人名，加记忆里出现在原话中的人。
        organizations: 记忆里 ``kind=organization`` 且出现在原话里的名字。
        tainted: 本轮是否已碰过外来内容。
        search_connected: 搜索接了没有。
        verified_known: 记忆里这个对象已有已证实的断言。
        agenda_mentions: 近 14 天的日程标题里出现了这个对象。
    """

    owner_text: str
    people: tuple[str, ...] = ()
    organizations: tuple[str, ...] = ()
    tainted: bool = False
    search_connected: bool = True
    verified_known: bool = False
    agenda_mentions: bool = False


@dataclass(frozen=True)
class Signals:
    """从原话算出的信号。"""

    ask: bool
    watch: bool
    doubt: bool
    public: bool
    anchor: bool
    private: bool
    wants_private: bool


@dataclass(frozen=True)
class GapVerdict:
    """判定：查不查、急不急、盯不盯、要不要明说「没法到外面查」，按的是第几条。"""

    kind: Verdict
    urgency: Literal["now", "lead"] | None
    rule: int
    subject: str = ""
    watch: bool = False
    announce: bool = False

    @property
    def outside(self) -> bool:
        """这一句该不该到外面查（给不给本线的工具）。"""
        return self.kind in ("owner_asked", "gap") and self.urgency == "now"


def _has(text: str, words: tuple[str, ...]) -> bool:
    """归一后的原话里有没有任何一个词。"""
    return any(fold(w) in text for w in words)


def org_names(owner_text: str) -> list[str]:
    """原话里像组织名的片段（后缀前至多两个字，如「云帆科技」「鼎晟资本」）。"""
    return [m.group(1) + m.group(2) for m in _ORG_NAME.finditer(owner_text)]


def subject_of(facts: GapFacts) -> str:
    """这句话说的对象：记忆里的组织、领会出的人、原话里像组织名的片段；都没有为空串。"""
    names = [*facts.organizations, *facts.people, *org_names(facts.owner_text)]
    return names[0][:40] if names else ""


def _public(text: str, facts: GapFacts, *, private: bool) -> bool:
    """公开可查：对象是组织、或是公开的事、或是人加公开的一面。

    问的是人的私事时，「医院」不算公开可查的组织、人的公开一面也不算（「老周住院了，在哪家医院」
    问的是他的病，不是医院；安全评审 S3）。
    """
    suffixes = tuple(x for x in ORG_SUFFIXES if x not in HEALTH_PLACES) if private \
        else ORG_SUFFIXES
    has_org = (bool(facts.organizations) or _has(text, suffixes)
               or bool(_ORG_LATIN.search(facts.owner_text)))
    if has_org or _has(text, PUBLIC_WORDS):
        return True
    # 带着私事时，人的「在哪家」「做什么的」多半问的就是那件私事，不算公开的一面
    return not private and bool(facts.people) and _has(text, PERSON_FACETS)


def _anchor(text: str, facts: GapFacts) -> bool:
    """眼前：原话有 14 天内的时间说法，或近 14 天的日程提到这个对象。"""
    return facts.agenda_mentions or _has(text, ANCHOR_WORDS) or bool(_DAY_OF_MONTH.search(text))


def signals(facts: GapFacts) -> Signals:
    """算四个信号与私事。"""
    text = fold(facts.owner_text)
    raw = facts.owner_text.strip()
    question = raw.endswith(QUESTION_ENDS) or _has(text, QUESTION_WORDS)
    ask = _has(text, ASK_WORDS) or question
    private = bool(facts.people) and _has(text, PRIVATE_TOPICS)
    wants = ask and any(asked_for(fold(w), facts.owner_text) for w in PRIVATE_TOPICS
                        if fold(w) in text)
    return Signals(ask=ask, watch=ask and _has(text, WATCH_WORDS), doubt=_has(text, DOUBT_WORDS),
                   public=_public(text, facts, private=private), anchor=_anchor(text, facts),
                   private=private, wants_private=wants)


def judge_gap(facts: GapFacts) -> GapVerdict:
    """按第 5.2 节八条自上而下取第一条。"""
    s = signals(facts)
    subject = subject_of(facts)
    if facts.tainted:
        return GapVerdict("none", None, 1, subject)
    if not (s.ask or s.doubt):
        return GapVerdict("none", None, 2, subject)
    if not s.public and not (s.private and s.wants_private):
        return GapVerdict("none", None, 3, subject)
    if not facts.search_connected:
        return GapVerdict("no_outside", "lead", 4, subject, announce=s.ask or s.anchor)
    if s.ask:
        return GapVerdict("owner_asked", "now", 5, subject, watch=s.watch)
    if facts.verified_known:
        return GapVerdict("none", None, 6, subject)
    if s.anchor:
        return GapVerdict("gap", "now", 7, subject)
    return GapVerdict("gap", "lead", 8, subject)


__all__ = ["ANCHOR_WORDS", "ASK_WORDS", "DOUBT_WORDS", "ORG_SUFFIXES", "PERSON_FACETS",
           "PUBLIC_WORDS", "GapFacts", "GapVerdict", "Signals", "Verdict", "judge_gap",
           "org_names", "signals", "subject_of"]
