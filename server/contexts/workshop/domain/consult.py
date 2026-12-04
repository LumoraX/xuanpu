"""会诊：几位匠人各自给结论，再由一次比对把一致与分歧照实列出（纯领域，N7 设计稿第 5.6 节）。

比对要读懂几份文字结论，代码做不到，所以比对仍由一位匠人做；但它交的 md 由这里的规则验收：
四节齐全、每位参与者恰一条且与原文有 6 字连续相同、每条分歧点到至少两位、每节至多 10 条每条至多
200 字、文件名里的分歧条数与「分歧」节一致。分歧条数由代码数，结论由代码拼。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.workshop.api import ConsultId, ConsultStatus, JobId

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ConsultState = Literal["running", "comparing", "concluded", "failed", "cancelled"]
"""会诊的状态；``comparing`` 对外仍是 ``running``。"""

LIVE: frozenset[ConsultState] = frozenset({"running", "comparing"})
"""进行中：同一委托同时至多一场。"""

PARTICIPANT_SECTIONS = ("结论", "依据", "拿不准的")
"""参与者报告必有的三节。"""

COMPARE_SECTIONS = ("比对结论", "各自的结论", "一致的", "分歧")
"""比对报告必有的四节。"""

TEXT_KINDS = ("md", "html", "docx")
"""交得出文字结论的成果种类（按这个先后取参与者的期望成果）。"""

MAX_ITEMS = 10
MAX_ITEM_CHARS = 200
MAX_CONCLUSION = 1000
SAME_RUN = 6
NONE_ITEM = "无"
_NAME = re.compile(r"【([^【】]{1,40})】")
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d{1,2}[.、)])\s*")
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class Consult:
    """一场会诊（集合 ``workshop.consult``）。"""

    id: ConsultId
    question: str
    artisan_ids: tuple[str, ...]
    participant_job_ids: tuple[JobId, ...]
    compare_job_id: JobId | None
    state: ConsultState
    conclusion: str | None
    agreements: tuple[str, ...]
    disagreements: tuple[str, ...]
    needs_by_job: dict[str, str]
    commission_id: str | None
    matter_id: str | None
    tools: tuple[str, ...]
    created_at: datetime
    concluded_at: datetime | None = None

    def to_body(self) -> dict[str, Any]:
        """转成可存的字典。"""
        return {
            "question": self.question, "artisan_ids": list(self.artisan_ids),
            "participant_job_ids": list(self.participant_job_ids),
            "compare_job_id": self.compare_job_id, "state": self.state,
            "conclusion": self.conclusion, "agreements": list(self.agreements),
            "disagreements": list(self.disagreements), "needs_by_job": dict(self.needs_by_job),
            "commission_id": self.commission_id, "matter_id": self.matter_id,
            "tools": list(self.tools), "created_at": self.created_at.isoformat(),
            "concluded_at": None if self.concluded_at is None else self.concluded_at.isoformat(),
        }

    @classmethod
    def from_body(cls, id: str, body: dict[str, Any]) -> Consult:  # noqa: A002
        """从存的字典还原；缺字段直接抛 ``KeyError``。"""
        concluded = body["concluded_at"]
        return cls(
            id=ConsultId(id), question=body["question"], artisan_ids=tuple(body["artisan_ids"]),
            participant_job_ids=tuple(JobId(j) for j in body["participant_job_ids"]),
            compare_job_id=body["compare_job_id"], state=body["state"],
            conclusion=body["conclusion"], agreements=tuple(body["agreements"]),
            disagreements=tuple(body["disagreements"]), needs_by_job=dict(body["needs_by_job"]),
            commission_id=body["commission_id"], matter_id=body["matter_id"],
            tools=tuple(body["tools"]), created_at=datetime.fromisoformat(body["created_at"]),
            concluded_at=None if concluded is None else datetime.fromisoformat(concluded))

    def status(self, artifact_ids: tuple[str, ...]) -> ConsultStatus:
        """对外的样子：比对中对外仍算进行中；派工列参与者与（若有）比对。"""
        jobs = self.participant_job_ids + (
            () if self.compare_job_id is None else (self.compare_job_id,))
        state = "running" if self.state == "comparing" else self.state
        return ConsultStatus(consult_id=self.id, state=state, job_ids=jobs,
                             conclusion=self.conclusion, agreements=self.agreements,
                             disagreements=self.disagreements, artifact_ids=artifact_ids)

    def finish(self, state: ConsultState, *, at: datetime, **changes: Any) -> Consult:
        """走到终态（结论、失败、取消）。"""
        return replace(self, state=state, concluded_at=at, **changes)


def participant_brief(question: str) -> str:
    """参与者的交代。"""
    return (f"会诊题目：{question}。你是几位独立给结论的匠人之一，看不到别人的结论。"
            f"报告要有三节：{'、'.join(PARTICIPANT_SECTIONS)}。")


def compare_brief(question: str, names: Sequence[str]) -> str:
    """比对者的交代：照 ``consult-compare`` 技能的四节规则写。"""
    who = "、".join(f"【{n}】" for n in names)
    return (f"会诊比对：题目「{question}」。输入里是 {who} 各自交的结论（inputs/relay/ 下），"
            f"按 consult-compare 技能写一份 md：四节「{'」「'.join(COMPARE_SECTIONS)}」；"
            "「各自的结论」每位恰好一条、以【匠人名】开头、摘录原文；「分歧」每条点到至少两位，"
            "没有分歧只写一条「无」；文件名必须是「会诊比对（K 处分歧）.md」，K 是分歧的条数。")


def compare_file_name(disagreements: int) -> str:
    """比对成果的文件名：分歧条数因此一定出现在主人眼前。"""
    return f"会诊比对（{disagreements} 处分歧）.md"


@dataclass(frozen=True)
class CompareDoc:
    """比对报告的四节（每节是条目原文）；缺的节是 ``None``。"""

    sections: dict[str, list[str] | None] = field(default_factory=dict)

    def items(self, title: str) -> list[str]:
        """某一节的条目；缺节交回空。"""
        return list(self.sections.get(title) or [])

    def real(self, title: str) -> list[str]:
        """去掉唯一一条「无」之后的条目。"""
        items = self.items(title)
        return [] if items == [NONE_ITEM] else items


def squash(text: str) -> str:
    """去掉全部空白。"""
    return _SPACE.sub("", text)


def parse_compare(blocks: Sequence[tuple[bool, str]]) -> CompareDoc:
    """按（是不是标题, 文字）的块切出四节；条目去掉列表符号。"""
    wanted = {squash(t): t for t in COMPARE_SECTIONS}
    sections: dict[str, list[str] | None] = dict.fromkeys(COMPARE_SECTIONS)
    current: str | None = None
    for is_heading, text in blocks:
        if is_heading:
            current = wanted.get(squash(text))
            if current is not None:
                sections[current] = []
            continue
        item = _BULLET.sub("", text).strip()
        if current is not None and item:
            sections[current].append(item)  # type: ignore[union-attr]
    return CompareDoc(sections)


def _shares_run(entry: str, original: str) -> bool:
    """``entry`` 与 ``original`` 至少有一段 ``SAME_RUN`` 个字连续相同（去空白后比）。"""
    a, b = squash(entry), squash(original)
    return any(a[i:i + SAME_RUN] in b for i in range(len(a) - SAME_RUN + 1))


def _shape_problems(doc: CompareDoc) -> list[str]:
    """规则 1、4：四节齐全；每节至多 10 条、每条至多 200 字；一节不能是空的。"""
    problems = [f"比对报告缺少「{t}」一节" for t in COMPARE_SECTIONS if doc.sections.get(t) is None]
    for title in COMPARE_SECTIONS:
        items = doc.items(title)
        if doc.sections.get(title) is not None and not items:
            problems.append(f"「{title}」一节是空的（没有就写「无」）")
        if len(items) > MAX_ITEMS:
            problems.append(f"「{title}」至多 {MAX_ITEMS} 条")
        if any(len(i) > MAX_ITEM_CHARS for i in items):
            problems.append(f"「{title}」每条至多 {MAX_ITEM_CHARS} 字")
    return problems


def _each_problems(doc: CompareDoc, conclusions: Mapping[str, str]) -> list[str]:
    """规则 2：每位交回结论的参与者恰好一条、以【名】开头、与原文有 6 字连续相同。"""
    problems: list[str] = []
    entries = doc.items("各自的结论")
    for name, original in conclusions.items():
        mine = [e for e in entries if e.startswith(f"【{name}】")]
        if len(mine) != 1:
            problems.append(f"「各自的结论」里【{name}】要恰好一条")
        elif not _shares_run(mine[0][len(name) + 2:], original):
            problems.append(f"【{name}】的结论要摘录原文（至少 {SAME_RUN} 个字与原文连续相同）")
    strangers = [e for e in entries if not any(e.startswith(f"【{n}】") for n in conclusions)]
    if strangers:
        problems.append("「各自的结论」里有不是这几位参与者的条目")
    return problems


def _split_problems(doc: CompareDoc, names: Sequence[str]) -> list[str]:
    """规则 3：每条分歧点到至少两位不同的参与者；「无」只能单独一条。"""
    items = doc.items("分歧")
    problems: list[str] = []
    for title in ("一致的", "分歧"):
        if NONE_ITEM in doc.items(title) and doc.items(title) != [NONE_ITEM]:
            problems.append(f"「{title}」写了「无」就不能再有别的条目")
    if items != [NONE_ITEM]:
        for item in items:
            named = {n for n in _NAME.findall(item) if n in names}
            if len(named) < 2:
                problems.append(f"这条分歧没有点到至少两位匠人：{item[:40]}")
    return problems


def compare_problems(doc: CompareDoc, *, file_name: str,
                     conclusions: Mapping[str, str]) -> tuple[str, ...]:
    """比对报告的全部问题（空表示通过）；``conclusions`` 是参与者名字 → 原文「结论」节。"""
    problems = _shape_problems(doc)
    if not problems:
        problems += _each_problems(doc, conclusions)
        problems += _split_problems(doc, list(conclusions))
        expected = compare_file_name(len(doc.real("分歧")))
        if file_name != expected:
            problems.append(f"比对成果的文件名要是「{expected}」")
    return tuple(problems)


def compose_conclusion(doc: CompareDoc) -> str:
    """代码拼的结论：先说有几处分歧要主人定，再接「比对结论」；至多 1000 字。"""
    k = len(doc.real("分歧"))
    head = f"几位匠人有 {k} 处分歧，要你来定。" if k else "几位匠人结论一致。"
    return (head + "".join(doc.items("比对结论")))[:MAX_CONCLUSION]
