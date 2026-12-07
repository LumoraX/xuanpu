"""组织管家目标对齐与冲突检测（O2 设计稿第 5.1 节）：纯规则，不碰 IO。

只导入 ``server.contexts.organization.api`` 与 ``steward`` 自身模块，严格遵守上下文独立边界。
绝不含任何成员打分或排名逻辑。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.domain.attention import Candidate
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from server.contexts.organization.api import Goal, Seat

_MAX_LINE = 200
_MAX_TOTAL_LINES = 12
_CONFLICT_CUES = ("临时", "加塞", "插队", "紧急", "马上", "先做", "改做", "推迟", "暂停",
                  "urgent", "rush", "reprioritize", "drop everything")
"""管理员临时交代可能冲击高优先级目标的提示词（代码辅助检测）。"""

_GUIDANCE_LINE = (
    "组织管家准则：按生效目标排先后；管理员新交代与高优先级目标撞期或挤占同一席位时先坦诚指出再给选项；"
    "派活到席位用 organization_dispatch。"
)
"""仅注入组织主人上下文（绝不进入个人主人的系统提示）。"""


def format_goals_and_seats(goals: Sequence[Goal], seats: Sequence[Seat]) -> tuple[str, ...]:
    """把当前生效的 ≤ 5 条组织目标与席位表拼成可信上下文行（至多 12 行，每行 ≤ 200 字）。"""
    seat_names = {s.seat_id: s.name for s in seats}
    lines: list[str] = [_GUIDANCE_LINE[:_MAX_LINE]]
    for g in goals[:5]:
        owner_seat = seat_names.get(g.responsible_seat_id, str(g.responsible_seat_id))
        criteria = f"；达成：{g.criteria}" if g.criteria else ""
        line = f"目标P{g.priority}：{g.title}（期限 {g.deadline.isoformat()}，负责席位：{owner_seat}{criteria}）"
        lines.append(line[:_MAX_LINE])
    remaining = _MAX_TOTAL_LINES - len(lines)
    for s in seats[:remaining]:
        role = "审批席" if s.is_approver else "办事席"
        line = f"席位[{s.seat_id}] {s.name}（{s.holder_kind}/{role}，{s.sla_hours}h）：{s.responsibility}"
        lines.append(line[:_MAX_LINE])
    return tuple(lines[:_MAX_TOTAL_LINES])


def detect_goal_conflicts(
    goals: Sequence[Goal],
    seats: Sequence[Seat],
    owner_text: str,
    *,
    today: date,
) -> list[Candidate]:
    """检测管理员的新交代是否与当前高优先级组织目标撞期或挤占同一负责席位。"""
    if not goals or not owner_text.strip():
        return []
    text_lower = owner_text.lower()
    has_cue = any(cue in text_lower for cue in _CONFLICT_CUES)
    seat_by_id = {s.seat_id: s for s in seats}
    candidates: list[Candidate] = []

    for g in goals:
        if g.state != "active":
            continue
        seat = seat_by_id.get(g.responsible_seat_id)
        mentions_seat = seat is not None and seat.name in owner_text
        days_left = (g.deadline - today).days
        urgent_top_goal = g.priority <= 2 and days_left <= 14

        if not (has_cue and (urgent_top_goal or mentions_seat)) and not (
            mentions_seat and urgent_top_goal
        ):
            continue

        seat_label = seat.name if seat is not None else str(g.responsible_seat_id)
        summary = (
            f"新交代可能与第 {g.priority} 优先级目标「{g.title}」"
            f"（负责席位：{seat_label}，期限 {g.deadline.isoformat()}）冲突，请先说明影响并给排期选项"
        )[:_MAX_LINE]
        candidates.append(
            Candidate(
                stable_id=f"org_goal_conflict:{g.goal_id}",
                kind="conflict",
                ref=str(g.goal_id),
                evidence_ref=None,
                summary=summary,
                urgency=0.95 if g.priority == 1 else 0.8,
                label=OWNER_LABEL,
            ),
        )
    return candidates


__all__ = ["detect_goal_conflicts", "format_goals_and_seats"]
