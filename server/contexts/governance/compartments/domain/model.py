"""隔间状态机、数据分类标记、标签流向与私事理由剥离纯函数（O3）。

不碰 IO：所有状态转换校验、跨隔间流向判定、以及发往组织的交办回应固定模板都在这里以纯代码锁死，
保证私事对话原文与看病/家事理由绝不进入互联信封。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.contexts.governance.compartments_api import CompartmentRecord
    from server.kernel.federation.ports import FederationTopic
    from server.kernel.scope import Compartment, Label

COMPARTMENT_COLLECTION = "governance.compartment"
"""主人名下组织隔间台账的文档集合（W4-0 契约稿第 10.3 节）。"""

NOTE_MARK_COLLECTION = "governance.compartment_note_mark"
"""隔间内文档的归类标记（个人笔记 ``personal_note`` vs 组织缓存 ``org_cache``）。"""

OriginKind = Literal["personal_note", "org_cache"]
"""隔间内文件或记忆条目的归属类型。"""

AssignmentAction = Literal["accepted", "declined", "reschedule", "deliver"]
"""成员回应组织交办的四种结构化动作。"""

ASSIGNMENT_ACTIONS: tuple[AssignmentAction, ...] = (
    "accepted",
    "declined",
    "reschedule",
    "deliver",
)

_MAX_DISPLAY_NAME = 200
_MAX_PROPOSED_TIME = 64
_MAX_OUTCOME_SUMMARY = 300

# 提取结构化日期或时间短语，避免任何自由文本把私事理由混进 proposed_time
_TIME_TOKEN_RE = re.compile(
    r"(?:"
    r"\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?"
    r"|\d{1,2}月\d{1,2}[日号](?:[上下]午|中午|晚上)?(?:\d{1,2}[:点时]\d{0,2})?"
    r"|(?:下下周|下周|本周|这周|周|星期)[一二三四五六日天](?:[上下]午|中午|晚上)?(?:\d{1,2}[:点时]\d{0,2})?"
    r"|(?:今天|明天|后天|大后天)(?:[上下]午|中午|晚上)?(?:\d{1,2}[:点时]\d{0,2})?"
    r"|\d{1,2}:\d{2}"
    r")"
)
_PRIVATE_HINT_RE = re.compile(
    r"(医院|看病|体检|孩子|家人|家里|父母|生病|私人|私事|请假|手术|陪护|感冒|发烧|聚餐|约会)"
)


@dataclass(frozen=True)
class NoteMark:
    """一条归类标记：指明某份文件或记忆条目是本人笔记还是组织工作缓存。"""

    mark_id: str
    kind: Literal["vault_file", "memory_assertion", "memory_note", "memory_entity"]
    target_id: str
    realm_id: str
    origin_kind: OriginKind
    created_at: datetime


def validate_open_input(realm_id: str, display_name: str) -> tuple[str, str]:
    """校验并规范化开隔间的标识与显示名。

    Raises:
        InvalidRequestError: ``realm_id`` 或 ``display_name`` 为空、含空白或超长。
    """
    rid = realm_id.strip()
    name = display_name.strip()
    if not rid or any(ch.isspace() for ch in rid):
        raise InvalidRequestError("隔间号不能为空且不能包含空白字符")
    if not name:
        raise InvalidRequestError("隔间名称不能为空")
    if len(name) > _MAX_DISPLAY_NAME:
        raise InvalidRequestError(f"隔间名称不能超过 {_MAX_DISPLAY_NAME} 字")
    return rid, name


def check_can_open(existing: CompartmentRecord | None, realm_id: str) -> None:
    """校验能否开启隔间：同号已处于 ``active`` 抛 ``ConflictError``，已退出可重开。"""
    if existing is not None and existing.state == "active":
        raise ConflictError(f"隔间 {realm_id} 已经开着")


def check_can_exit(existing: CompartmentRecord | None, realm_id: str) -> CompartmentRecord:
    """校验能否退出隔间：不存在抛 ``NotFoundError``，已退出抛 ``ConflictError``。"""
    if existing is None:
        raise NotFoundError(f"隔间 {realm_id} 不存在")
    if existing.state == "exited":
        raise ConflictError(f"隔间 {realm_id} 已经退出")
    return existing


def is_cross_compartment_flow(
    source_labels: Sequence[Label],
    target: Compartment,
) -> tuple[bool, tuple[Compartment, ...]]:
    """纯规则判断源标签是否流向了不同隔间，返回 ``(是否跨隔间, 去重保序的源隔间元组)``。"""
    sources: list[Compartment] = []
    for label in source_labels:
        if label.compartment != target and label.compartment not in sources:
            sources.append(label.compartment)
    return (bool(sources), tuple(sources))


def normalize_proposed_time(raw: str | None) -> str | None:
    """将建议时间清洗成不含私事理由的结构化短时间串。

    若入参夹杂私事语句（如「明天下午要带孩子去医院，改到周四」），只提取时间标记并剔除私事语段；
    无法提取且包含私事词时抛 ``InvalidRequestError``，绝不把私事理由放进发往组织的信封。
    """
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    tokens = _TIME_TOKEN_RE.findall(text)
    if _PRIVATE_HINT_RE.search(text):
        if not tokens:
            raise InvalidRequestError("建议时间里不能包含私事理由，请只填写日期或时间")
        # 若原句里既有原冲突时间又有目标改期时间（如「明天下午…改到周四」），取最后一个建议时间
        return str(tokens[-1])[:_MAX_PROPOSED_TIME]
    if len(text) > _MAX_PROPOSED_TIME:
        if tokens:
            return " ".join(dict.fromkeys(tokens))[:_MAX_PROPOSED_TIME]
        raise InvalidRequestError(f"建议时间不能超过 {_MAX_PROPOSED_TIME} 字")
    return text


def build_assignment_update_payload(
    *,
    assignment_id: str,
    action: AssignmentAction,
    proposed_time: str | None = None,
    artifact_ids: Sequence[str] = (),
    outcome_summary: str | None = None,
) -> tuple[FederationTopic, dict[str, Any]]:
    """构造发往组织的交办回应信封载荷（固定结构化模板，代码级剥离一切私事理由）。

    只输出协议允许的结构化字段：
    - ``accepted`` / ``declined``：``{"assignment_id", "state"}``；
    - ``reschedule``：``{"assignment_id", "state": "reschedule_requested", "proposed_time"}``；
    - ``deliver``：``{"assignment_id", "state": "pending_acceptance", "artifact_ids", "outcome_summary"}``。
    """
    aid = assignment_id.strip()
    if not aid:
        raise InvalidRequestError("交办号不能为空")
    if action == "accepted":
        return "assignment.update", {"assignment_id": aid, "state": "accepted"}
    if action == "declined":
        return "assignment.update", {"assignment_id": aid, "state": "declined"}
    if action == "reschedule":
        clean_time = normalize_proposed_time(proposed_time)
        if not clean_time:
            raise InvalidRequestError("商量改期必须给出建议时间")
        return "assignment.update", {
            "assignment_id": aid,
            "state": "reschedule_requested",
            "proposed_time": clean_time,
        }
    if action == "deliver":
        summary = (outcome_summary or "").strip()
        if not summary:
            raise InvalidRequestError("交付成果必须给出成果摘要")
        if _PRIVATE_HINT_RE.search(summary):
            raise InvalidRequestError("成果摘要不能包含个人私事信息")
        if len(summary) > _MAX_OUTCOME_SUMMARY:
            raise InvalidRequestError(f"成果摘要不能超过 {_MAX_OUTCOME_SUMMARY} 字")
        clean_artifacts = [item.strip() for item in artifact_ids if item.strip()]
        return "assignment.deliver", {
            "assignment_id": aid,
            "state": "pending_acceptance",
            "artifact_ids": clean_artifacts,
            "outcome_summary": summary,
        }
    raise InvalidRequestError(f"不认识的交办回应动作：{action!r}")


__all__ = [
    "ASSIGNMENT_ACTIONS",
    "COMPARTMENT_COLLECTION",
    "NOTE_MARK_COLLECTION",
    "AssignmentAction",
    "NoteMark",
    "OriginKind",
    "build_assignment_update_payload",
    "check_can_exit",
    "check_can_open",
    "is_cross_compartment_flow",
    "normalize_proposed_time",
    "validate_open_input",
]
