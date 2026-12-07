"""组织目标领域纯规则：生效上限 ≤ 5 条、优先级排序、按席位过滤（绝无成员打分/排名）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.organization.api import MAX_ACTIVE_GOALS
from server.kernel.errors import InvalidRequestError, QuotaExceededError

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from server.contexts.organization.api import Goal, Seat
    from server.kernel.federation.ports import BindingId

MAX_GOAL_TITLE = 120
"""目标标题上限。"""
MAX_GOAL_WHY = 300
"""目标理由上限。"""
MAX_GOAL_CRITERIA = 300
"""达成标准上限。"""


def validate_goal(goal: Goal, *, max_active: int = MAX_ACTIVE_GOALS) -> None:
    """校验组织目标标题、理由、达成标准与优先级合法性。

    Raises:
        InvalidRequestError: 字段超长、为空或优先级不在范围内。
    """
    if not str(goal.goal_id).strip():
        raise InvalidRequestError("目标标识不能为空")
    if not goal.title.strip() or len(goal.title) > MAX_GOAL_TITLE:
        raise InvalidRequestError(f"目标标题不能为空且 ≤ {MAX_GOAL_TITLE} 字")
    if len(goal.why) > MAX_GOAL_WHY:
        raise InvalidRequestError(f"目标理由 ≤ {MAX_GOAL_WHY} 字")
    if goal.criteria is not None and len(goal.criteria) > MAX_GOAL_CRITERIA:
        raise InvalidRequestError(f"达成标准 ≤ {MAX_GOAL_CRITERIA} 字")
    if not 1 <= goal.priority <= MAX_ACTIVE_GOALS:
        raise InvalidRequestError(f"目标优先级须在 1–{MAX_ACTIVE_GOALS} 之间")
    if max_active < 1 or max_active > MAX_ACTIVE_GOALS:
        raise InvalidRequestError(f"生效目标上限须在 1–{MAX_ACTIVE_GOALS} 之间")


def check_active_goal_quota(existing: Mapping[str, Goal], candidate: Goal, *,
                            max_active: int = MAX_ACTIVE_GOALS) -> None:
    """校验写入 ``candidate`` 后同时生效的目标不超过上限。

    修改已生效目标、停用目标或停用旧目标后再新增均允许；仅当新增生效名额且已满时抛
    ``QuotaExceededError``。
    """
    old = existing.get(candidate.goal_id)
    adds_active = candidate.state == "active" and (old is None or old.state != "active")
    if not adds_active:
        return
    active_count = sum(1 for item in existing.values() if item.state == "active")
    if active_count >= max_active:
        raise QuotaExceededError(f"同时生效的组织目标不超过 {max_active} 条，请先停用一条旧目标")


def sort_active_goals(goals: Iterable[Goal]) -> list[Goal]:
    """筛选生效中的目标，按优先级升序（同优先级按 ``goal_id`` 稳定排序）。"""
    return sorted((g for g in goals if g.state == "active"), key=lambda g: (g.priority, g.goal_id))


def filter_goals_for_member(goals: Iterable[Goal], seats: Iterable[Seat],
                            binding_id: BindingId) -> list[Goal]:
    """返回负责席位当前由该成员（``member`` 或 ``assisted``）坐的生效目标。"""
    my_seats = {
        s.seat_id
        for s in seats
        if s.holder_kind in ("member", "assisted") and s.member_binding_id == binding_id
    }
    return [g for g in sort_active_goals(goals) if g.responsible_seat_id in my_seats]


__all__ = [
    "MAX_GOAL_CRITERIA",
    "MAX_GOAL_TITLE",
    "MAX_GOAL_WHY",
    "check_active_goal_quota",
    "filter_goals_for_member",
    "sort_active_goals",
    "validate_goal",
]
