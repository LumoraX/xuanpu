"""组织制度与外部事件订阅纯规则：动作到审批席位匹配（缺省回落管理员）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.contexts.organization.api import SeatId
    from server.contexts.organization.v3.domain.seats import SeatState

MAX_CATEGORY_LEN = 120
"""制度动作类别名上限。"""
MAX_DESC_LEN = 200
"""制度或订阅说明上限。"""


@dataclass(frozen=True)
class OrgRule:
    """一条组织制度：规定某类动作/审批交给哪个审批席位，以及成员能否用自有匠人。"""

    rule_id: str
    action_category: str
    approver_seat_id: SeatId | None = None
    allow_member_artisans: bool = False
    max_amount: float | None = None
    description: str = ""


@dataclass(frozen=True)
class EventSubscription:
    """一条外部系统事件订阅：管理员显式开启后，组织管家才接该类外部事件。"""

    subscription_id: str
    source: str
    event_type: str
    target_seat_id: SeatId
    enabled: bool = True
    enabled_by_admin_id: str = ""
    description: str = ""


def validate_rule(rule: OrgRule) -> None:
    """校验组织制度字段合法性。"""
    if not rule.rule_id.strip():
        raise InvalidRequestError("制度标识不能为空")
    cat = rule.action_category.strip()
    if not cat or len(cat) > MAX_CATEGORY_LEN:
        raise InvalidRequestError(f"动作类别不能为空且 ≤ {MAX_CATEGORY_LEN} 字")
    if len(rule.description) > MAX_DESC_LEN:
        raise InvalidRequestError(f"制度说明 ≤ {MAX_DESC_LEN} 字")
    if rule.max_amount is not None and rule.max_amount < 0:
        raise InvalidRequestError("制度限额不能为负数")


def validate_subscription(sub: EventSubscription) -> None:
    """校验外部系统事件订阅字段合法性。"""
    if not sub.subscription_id.strip():
        raise InvalidRequestError("订阅标识不能为空")
    if not sub.source.strip() or len(sub.source) > MAX_CATEGORY_LEN:
        raise InvalidRequestError("外部事件来源不能为空")
    if not sub.event_type.strip() or len(sub.event_type) > MAX_CATEGORY_LEN:
        raise InvalidRequestError("外部事件类型不能为空")
    if not str(sub.target_seat_id).strip():
        raise InvalidRequestError("目标处理席位不能为空")
    if len(sub.description) > MAX_DESC_LEN:
        raise InvalidRequestError(f"订阅说明 ≤ {MAX_DESC_LEN} 字")


def match_rule(rules: Sequence[OrgRule], action_category: str) -> OrgRule | None:
    """按动作类别精确匹配组织制度；无匹配交回 ``None``。"""
    for rule in rules:
        if rule.action_category == action_category:
            return rule
    return None


def resolve_approver(rules: Sequence[OrgRule], seats: Mapping[SeatId, SeatState],
                     action_category: str) -> tuple[SeatState | None, OrgRule | None]:
    """按组织制度找负责该类动作的审批席位；无匹配、席位非审批席或待补人时回落唯一管理员（``None``）。"""
    rule = match_rule(rules, action_category)
    if rule is None or rule.approver_seat_id is None:
        return None, rule
    state = seats.get(rule.approver_seat_id)
    if state is None or state.vacant or not state.seat.is_approver:
        return None, rule
    return state, rule


def match_subscriptions(subs: Sequence[EventSubscription], *, source: str,
                        event_type: str) -> list[EventSubscription]:
    """找出已开启且匹配 ``(source, event_type)`` 的全部外部事件订阅。"""
    return [
        sub for sub in subs
        if sub.enabled and sub.source == source and sub.event_type == event_type
    ]


__all__ = [
    "MAX_CATEGORY_LEN",
    "MAX_DESC_LEN",
    "EventSubscription",
    "OrgRule",
    "match_rule",
    "match_subscriptions",
    "resolve_approver",
    "validate_rule",
    "validate_subscription",
]
