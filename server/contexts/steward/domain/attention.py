"""注意力：给要紧的事打分，挑出最多几条推给主人，其余留着。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from server.kernel.scope import OWNER_LABEL, Label

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping, Sequence
    from datetime import datetime

# 第二版加 contradiction（记忆里的矛盾）、interest（主人关心的事有新动静）；第一版不产这两种
ConcernKind = Literal["conflict", "stall", "deadline", "prep", "outside_unavailable", "decision",
                      "contradiction", "interest"]

# 各类事的影响分，数值是产品定的口径
IMPACT: Mapping[ConcernKind, float] = {
    "conflict": 0.9,
    "decision": 0.85,
    "deadline": 0.8,
    "outside_unavailable": 0.7,
    "prep": 0.6,
    "stall": 0.5,
    "contradiction": 0.75,
    "interest": 0.8,
}


@dataclass(frozen=True)
class Candidate:
    """一条候选的要紧事。stable_id 由平台算，用来去重与冷却。

    ``label`` 是摘要里用到的数据的标签：摘要引了外来内容（如外部日历的标题）时如实标 external，
    接进回复或通知时整条随之标 external（CaMeL：下一轮不进规划）。
    """

    stable_id: str
    kind: ConcernKind
    ref: str | None
    evidence_ref: str | None
    summary: str
    urgency: float
    confidence: float = 1.0
    freshness: float = 1.0
    label: Label = OWNER_LABEL


@dataclass(frozen=True)
class Selection:
    """挑选结果：推给主人的与先留着的。"""

    surfaced: tuple[Candidate, ...]
    held: tuple[Candidate, ...]


def _clamp(value: float) -> float:
    """夹到 0 到 1。"""
    return min(1.0, max(0.0, value))


def score(c: Candidate) -> float:
    """影响 × 紧迫 × 置信 × 新鲜，各因子先夹到 0–1，保留 4 位小数。"""
    raw = (
        IMPACT[c.kind] * _clamp(c.urgency) * _clamp(c.confidence) * _clamp(c.freshness)
    )
    return round(raw, 4)


def urgency_for(due: datetime | None, now: datetime) -> float:
    """按距期限的远近给紧迫分；没有期限算 0.5。"""
    if due is None:
        return 0.5
    left = (due - now).total_seconds()
    if left <= 0:
        return 1.0
    if left <= 86400:
        return 0.9
    if left <= 3 * 86400:
        return 0.6
    return 0.3


def select(
    cands: Sequence[Candidate],
    *,
    max_surfaced: int,
    recently_surfaced: Collection[str],
) -> Selection:
    """同 id 留高分，按 (-分, id) 排序；刚推过的与超额的进 held。结果与输入顺序无关。"""
    best: dict[str, Candidate] = {}
    for c in cands:
        kept = best.get(c.stable_id)
        if kept is None or (score(c), c.urgency) > (score(kept), kept.urgency):
            best[c.stable_id] = c
    ordered = sorted(best.values(), key=lambda c: (-score(c), c.stable_id))
    surfaced: list[Candidate] = []
    held: list[Candidate] = []
    for c in ordered:
        if c.stable_id not in recently_surfaced and len(surfaced) < max_surfaced:
            surfaced.append(c)
        else:
            held.append(c)
    return Selection(surfaced=tuple(surfaced), held=tuple(held))
