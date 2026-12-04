"""对照版图的措辞：出处、时间、一行关联、一行语义命中、一行矛盾（纯函数，每行 ≤ 200 字）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.contexts.memory.api import Assertion, Provenance, Relation

__all__ = ["MAX_LINE", "PREDICATE_TEXT", "SINGLE_VALUED_WORDS", "assertion_line", "clip",
           "month", "predicate_name", "provenance_text", "relation_line", "strictest",
           "trusted"]

MAX_LINE = 200
EXTERNAL_MAX = 60
"""外面来的值在摘要里至多几个字。"""

_PROVENANCE: dict[str, str] = {"owner_said": "主人说的", "verified": "已证实",
                               "pending": "待核实", "inferred": "推演"}
PREDICATE_TEXT: dict[str, str] = {
    "works_at": "任职于", "title": "职务", "department": "部门", "city": "城市",
    "birthday": "生日", "gender": "性别", "mentions": "提到"}
"""常见谓词的中文名（管家侧不 import 记忆的谓词表）。"""
SINGLE_VALUED_WORDS: dict[str, str] = {
    "works_at": "works_at", "任职": "works_at", "任职于": "works_at", "公司": "works_at",
    "单位": "works_at", "title": "title", "职务": "title", "职位": "title",
    "department": "department", "部门": "department", "city": "city", "城市": "city",
    "birthday": "birthday", "生日": "birthday", "gender": "gender", "性别": "gender"}
"""领会出的事实谓词 → 单值谓词（口径检查用）。"""


_TRUST_RANK = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
_SENSITIVITY_RANK = {"normal": 0, "private": 1, "secret": 2}


def strictest(labels: Sequence[Label]) -> Label:
    """最严的标签：可信度、敏感度各取最严（管家侧不 import 记忆内部的同名函数）。"""
    trust = max((lb.trust for lb in labels), key=_TRUST_RANK.__getitem__)
    sensitivity = max((lb.sensitivity for lb in labels), key=_SENSITIVITY_RANK.__getitem__)
    return Label(labels[0].compartment, trust, sensitivity)


def clip(text: str, limit: int = MAX_LINE) -> str:
    """截到 ``limit`` 字（超了末尾一个省略号）。"""
    return text if len(text) <= limit else text[:limit - 1] + "…"


def provenance_text(p: Provenance) -> str:
    """出处的中文。"""
    return _PROVENANCE[p]


def trusted(trust: str, sensitivity: str = "normal") -> bool:
    """能不能进规划上下文：可信度是主人或已证实，且不是 secret。"""
    return trust in ("owner", "verified") and sensitivity != "secret"


def month(dt: datetime) -> str:
    """记的时间说成「九月」这种月份（跨年带年份）。"""
    names = "一二三四五六七八九十"
    m = dt.month
    zh = names[m - 1] if m <= 10 else "十" + names[m - 11]
    return f"{zh}月"


def predicate_name(predicate: str) -> str:
    """谓词给人看的名字：常见的中文，``rel.*``、``note.*`` 取后缀。"""
    if predicate in PREDICATE_TEXT:
        return PREDICATE_TEXT[predicate]
    for prefix in ("rel.", "note."):
        if predicate.startswith(prefix):
            return predicate[len(prefix):]
    return predicate


def relation_line(r: Relation) -> str:
    """一行关联：一跳说谓词；多跳只说间接相连。推演的一律标「推演」。"""
    prov = provenance_text(r.provenance)
    if r.hops == 1:
        return clip(f"{r.subject_name} {predicate_name(r.predicate)} {r.object_name}（{prov}）")
    note = "推演：可能有交集，拿不准" if r.provenance == "inferred" else prov
    return clip(f"{r.subject_name} 与 {r.object_name} 经 {r.hops} 层关系间接相连（{note}）")


def assertion_line(a: Assertion, subject_name: str) -> str:
    """一行语义命中：主语、事、何时记的、出处。"""
    return clip(f"{subject_name}：{a.value}（{month(a.recorded_at)}记，"
                f"{provenance_text(a.provenance)}）")
