"""匠人坐席代码验收（``SeatAcceptance``，O2 设计稿第 5.2 节）：纯规则，不碰 IO。

匠人（含坐审批席位的匠人）不能直接让结论生效：产出必须经本模块代码校验——
1. 席位确实由匠人参与（``artisan`` 或 ``assisted``）且绑定了匠人标识；
2. 未染外部不可信内容（``trust == "external"`` 一律不自动通过）；
3. 审批结论要求席位 ``is_approver=True`` 且权限覆盖该动作类别；
4. 结构完整（摘要与理由非空且在字数上限内；若制度有限额则未超额）。
任一项不过均不予结案，并标 ``escalate_to_admin=True`` 升级唯一管理员「等我」。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from server.contexts.organization.api import AssignmentId, Seat
    from server.kernel.scope import Label

ArtisanDecision = Literal["approved", "rejected", "deliverable"]
"""匠人提交的结论类型：审批通过、审批拒绝或一般办事交付物。"""

MAX_SUMMARY_LEN = 500
"""验收结论摘要上限。"""
MAX_RATIONALE_LEN = 1000
"""验收结论理由上限。"""


@dataclass(frozen=True)
class ArtisanSubmission:
    """匠人坐席交付给组织管家验收的结构化结果。"""

    assignment_id: AssignmentId
    seat: Seat
    action_category: str
    decision: ArtisanDecision
    summary: str
    rationale: str
    artifact_ids: tuple[str, ...] = ()
    amount: float | None = None
    labels: tuple[Label, ...] = ()


@dataclass(frozen=True)
class AcceptanceResult:
    """``SeatAcceptance`` 代码验收结果。"""

    accepted: bool
    reasons: tuple[str, ...]
    escalate_to_admin: bool


def _is_tainted(labels: tuple[Label, ...]) -> bool:
    """输入或过程标签里是否染了外来不可信内容。"""
    return any(label.trust == "external" for label in labels)


def _check_structure(submission: ArtisanSubmission) -> list[str]:
    """检查结论或交付物的结构完整性。"""
    reasons: list[str] = []
    summary = submission.summary.strip()
    rationale = submission.rationale.strip()
    if not summary or len(summary) > MAX_SUMMARY_LEN:
        reasons.append(f"成果摘要缺失或超过 {MAX_SUMMARY_LEN} 字")
    if submission.decision in ("approved", "rejected"):
        if not rationale or len(rationale) > MAX_RATIONALE_LEN:
            reasons.append(f"审批理由缺失或超过 {MAX_RATIONALE_LEN} 字")
    elif not submission.artifact_ids and not rationale:
        reasons.append("交付物缺少成果引用或说明理由")
    return reasons


def verify_artisan_approval(submission: ArtisanSubmission, *,
                            rule_max_amount: float | None = None) -> AcceptanceResult:
    """校验匠人坐席（含审批席位）的结论与产出是否通过代码验收。"""
    reasons: list[str] = []
    seat = submission.seat
    if seat.holder_kind not in ("artisan", "assisted") or not seat.artisan_id:
        reasons.append("该席位当前未由匠人参与，不适用匠人验收")

    tainted = _is_tainted(submission.labels)
    is_approval = submission.decision in ("approved", "rejected")
    if tainted and (is_approval or seat.is_approver):
        reasons.append("结论染有外部不可信内容（trust=external），须由管理员拍板")

    if is_approval:
        if not seat.is_approver:
            reasons.append("该席位不是审批席位，无权产出审批结论")
        if not submission.action_category or submission.action_category not in seat.permissions:
            reasons.append(f"席位权限未覆盖审批类别：{submission.action_category!r}")
    elif submission.action_category and seat.permissions and (
        submission.action_category not in seat.permissions
    ):
        reasons.append(f"席位权限未覆盖动作类别：{submission.action_category!r}")

    if rule_max_amount is not None and submission.amount is not None:
        if submission.amount > rule_max_amount:
            reasons.append(f"金额 {submission.amount} 超出制度限额 {rule_max_amount}，须升级管理员")

    reasons.extend(_check_structure(submission))
    passed = not reasons
    return AcceptanceResult(accepted=passed, reasons=tuple(reasons), escalate_to_admin=not passed)


__all__ = [
    "MAX_RATIONALE_LEN",
    "MAX_SUMMARY_LEN",
    "AcceptanceResult",
    "ArtisanDecision",
    "ArtisanSubmission",
    "verify_artisan_approval",
]
