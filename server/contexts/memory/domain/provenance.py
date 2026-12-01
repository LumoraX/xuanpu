"""出处规则（设计稿 5.3）、偏好规则（5.5）、敏感标签（5.6）与排序键。

全部由代码保证：草稿不合规则就抛，不悄悄降级出处、不悄悄截断值。
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.memory.api import PreferenceIsGrant, ProvenanceViolation
from server.contexts.memory.domain.model import (
    MAX_PENDING_VALUE,
    MAX_VALUE,
    PROVENANCE_RANK,
    SOURCE_KINDS,
)
from server.contexts.memory.domain.predicates import check_predicate, is_preference, is_sensitive
from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from datetime import datetime

    from server.contexts.memory.api import AssertionDraft
    from server.contexts.memory.domain.model import AssertionRecord, EntityKind
    from server.kernel.scope import Label

__all__ = ["PROVENANCE_RANK", "check_draft", "effective_label", "sort_key"]

_TRUST_FOR: dict[str, frozenset[str]] = {
    "owner_said": frozenset({"owner"}),
    "verified": frozenset({"owner", "verified"}),
    "inferred": frozenset({"inferred"}),
}
"""每种出处要求的标签可信度；``pending`` 不限。"""


def check_draft(draft: AssertionDraft, *, subject_kind: EntityKind) -> None:
    """按出处、值、谓词、偏好的规则校验一份草稿。

    Raises:
        ProvenanceViolation: 外部内容不是 pending，或出处与标签可信度、证据不合。
        PreferenceIsGrant: 偏好想管主人地盘以外的动作。
        UnknownPredicate: 谓词不认识。
        InvalidRequestError: 出处或来源种类不认识、值或置信度或时间不合法、偏好主语不是主人自己、
            非偏好带 ``applies_to``。
    """
    _check_origin(draft)
    _check_trust(draft)
    _check_shape(draft)
    _check_predicate_rules(draft, subject_kind)


def _check_origin(draft: AssertionDraft) -> None:
    """出处与来源种类认得；外部内容只能 pending，值只收 500 字以内的摘要。"""
    if draft.provenance not in PROVENANCE_RANK:
        raise InvalidRequestError("不认识的出处")
    if draft.source_kind not in SOURCE_KINDS:
        raise InvalidRequestError("不认识的来源种类")
    if draft.label.trust != "external":
        return
    if draft.provenance != "pending":
        raise ProvenanceViolation("含外部内容的断言只能以 pending 进来")
    if len(draft.value) > MAX_PENDING_VALUE:
        raise InvalidRequestError(f"外部内容只收 {MAX_PENDING_VALUE} 字以内的摘要")


def _check_trust(draft: AssertionDraft) -> None:
    """出处要求的标签可信度；已证实的必须带证据引用。"""
    if draft.provenance == "pending":
        return
    if draft.provenance == "verified" and not draft.source_ref:
        raise ProvenanceViolation("已证实的断言必须带证据引用")
    if draft.label.trust not in _TRUST_FOR[draft.provenance]:
        raise ProvenanceViolation("出处与标签的可信度不合")


def _check_time(dt: datetime | None) -> None:
    """时间可空；给了就必须带时区。"""
    if dt is not None and (dt.tzinfo is None or dt.utcoffset() is None):
        raise InvalidRequestError("时间必须带时区")


def _check_shape(draft: AssertionDraft) -> None:
    """值非空且不超长；置信度在 [0, 1]；有效期带时区且起不晚于止。"""
    if not draft.value.strip():
        raise InvalidRequestError("断言的值不能为空")
    if len(draft.value) > MAX_VALUE:
        raise InvalidRequestError(f"断言的值最长 {MAX_VALUE} 字")
    # NaN 与任何数比较都是假，一并拦下
    if math.isnan(draft.confidence) or not 0.0 <= draft.confidence <= 1.0:
        raise InvalidRequestError("置信度必须在 0 到 1 之间")
    _check_time(draft.valid_from)
    _check_time(draft.valid_to)
    if draft.valid_from is not None and draft.valid_to is not None \
            and draft.valid_from > draft.valid_to:
        raise InvalidRequestError("有效期的开始不能晚于结束")


def _check_predicate_rules(draft: AssertionDraft, subject_kind: EntityKind) -> None:
    """谓词认得；偏好只管主人自己、只管主人地盘；非偏好不带 ``applies_to``。"""
    check_predicate(draft.predicate)
    if not is_preference(draft.predicate):
        if draft.applies_to is not None:
            raise InvalidRequestError("只有偏好能带 applies_to")
        return
    if subject_kind != "self":
        raise InvalidRequestError("偏好的主语只能是主人自己")
    if draft.applies_to not in (None, EffectClass.OWNER_DOMAIN):
        # 想管对外、钱、审批、承诺的「别问我」等于长期授权，偏好不收
        raise PreferenceIsGrant("这等于长期授权，偏好只管主人自己地盘里的事")


def effective_label(label: Label, predicate: str, subject_kind: EntityKind) -> Label:
    """落库用的标签：关于别人的敏感谓词，敏感度至少 ``private``；只升不降。"""
    if subject_kind != "self" and is_sensitive(predicate) and label.sensitivity == "normal":
        return replace(label, sensitivity="private")
    return label


def sort_key(a: AssertionRecord) -> tuple[int, float, str]:
    """``find`` 的排序键：出处（主人说的在前）、记下时间（新的在前）、断言 id。"""
    cur = a.current
    return (PROVENANCE_RANK[cur.provenance], -cur.recorded_at.timestamp(), a.id)
