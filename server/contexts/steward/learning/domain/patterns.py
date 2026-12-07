"""重复委托模式检测的纯规则：结构指纹、14 天滑动窗口、非外来守卫与每周/90 天克制上限。

本模块不碰任何 IO。规则依据 E2 设计稿第 5.3 与第 7 节：
- 仅统计 ``origin != "external_derived"`` 且输入标签不含外部不可信或机密数据的样本；
- 按结构特征（输入扩展名组合 + 派工动作序列 + 交付格式 + 本事种类）计算确定性指纹；
- 在 ``pattern_window_days`` 滑动窗口内达到 ``repeat_threshold`` 次、本周提议数未达
  ``max_proposals_per_week``、且未处于 90 天拒绝静默期（``muted_until``）时允许起草提议。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.scope import Label

CapabilityKind = Literal["skill", "artisan"]
"""可提议的新本事种类：技能或匠人。"""

REJECT_MUTE_DAYS = 90
"""主人拒绝某模式提议后的静默天数（90 天内同指纹不再提议）。"""

WEEK_DAYS = 7
"""每周提议上限的滚动窗口天数。"""


@dataclass(frozen=True)
class CommissionSignature:
    """一次已完结委托的结构化特征（不含敏感原文内容）。"""

    input_extensions: tuple[str, ...]
    action_sequence: tuple[str, ...]
    output_format: str
    capability_kind: CapabilityKind = "skill"

    def normalized_extensions(self) -> tuple[str, ...]:
        """扩展名去点、转小写、去重排序。"""
        cleaned = {ext.strip().lstrip(".").lower() for ext in self.input_extensions if ext.strip()}
        return tuple(sorted(cleaned))

    def normalized_actions(self) -> tuple[str, ...]:
        """动作序列去空白、转小写并保序。"""
        return tuple(a.strip().lower() for a in self.action_sequence if a.strip())

    def normalized_output(self) -> str:
        """交付格式去空白转小写。"""
        return self.output_format.strip().lower()


@dataclass(frozen=True)
class PatternRecord:
    """一个重复委托模式在 ``steward.repeat_pattern`` 里的持久视图。"""

    pattern_id: str
    fingerprint: str
    summary: str
    capability_kind: CapabilityKind
    input_extensions: tuple[str, ...]
    action_sequence: tuple[str, ...]
    output_format: str
    occurrences: tuple[datetime, ...]
    muted_until: datetime | None = None
    last_proposed_at: datetime | None = None
    last_proposal_id: str | None = None
    last_spotted_count: int = 0
    draft_failures: int = 0


def compute_fingerprint(signature: CommissionSignature) -> str:
    """计算结构化特征的稳定短指纹（SHA-256 前 16 位小写 hex）。"""
    canonical = {
        "kind": signature.capability_kind,
        "ext": list(signature.normalized_extensions()),
        "actions": list(signature.normalized_actions()),
        "output": signature.normalized_output(),
    }
    raw = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def pattern_id_for(fingerprint: str) -> str:
    """由指纹生成稳定的模式文档标识。"""
    return f"pat_{fingerprint}"


def plugin_id_for(fingerprint: str, kind: CapabilityKind) -> str:
    """由指纹与种类生成合法的 ``plugin/1`` 插件标识。"""
    prefix = "forged-skill" if kind == "skill" else "forged-artisan"
    return f"{prefix}-{fingerprint[:10]}"


def is_eligible_sample(
    *,
    origin: str | None,
    labels: Sequence[Label],
) -> bool:
    """判定一个委托样本是否允许计入重复模式检测（红线 3 / E2 5.3 绝不染外）。

    - ``origin`` 为 ``external_derived``（大小写无关）一律拒绝；
    - 任一标签 ``trust == "external"`` 或 ``sensitivity == "secret"`` 一律拒绝；
    - 标签为空时按保守策略拒绝，防止未标来源的数据混入。
    """
    if origin is not None and origin.strip().lower() == "external_derived":
        return False
    if not labels:
        return False
    return all(lab.trust != "external" and lab.sensitivity != "secret" for lab in labels)


def prune_occurrences(
    occurrences: Sequence[datetime],
    *,
    now: datetime,
    window_days: int,
) -> tuple[datetime, ...]:
    """裁剪超出滑动窗口 ``window_days`` 的旧发生时刻，保留升序。"""
    cutoff = now - timedelta(days=window_days)
    kept = [at for at in occurrences if at >= cutoff]
    return tuple(sorted(kept))


def compute_muted_until(now: datetime, *, days: int = REJECT_MUTE_DAYS) -> datetime:
    """计算主人拒绝后的静默截止时间（默认 90 天）。"""
    return now + timedelta(days=days)


def proposals_in_recent_week(
    proposed_timestamps: Sequence[datetime],
    *,
    now: datetime,
) -> int:
    """统计最近 7 天内已向主人发出的本事提议数。"""
    cutoff = now - timedelta(days=WEEK_DAYS)
    return sum(1 for at in proposed_timestamps if at >= cutoff)


def can_propose(
    record: PatternRecord,
    *,
    now: datetime,
    window_days: int,
    repeat_threshold: int,
    proposals_this_week: int,
    max_proposals_per_week: int,
) -> tuple[bool, str]:
    """判断一个模式当前是否满足向主人起草并提议新本事的全部准入条件。

    返回 ``(是否允许, 原因码)``；允许时原因码为空串。
    """
    active = prune_occurrences(record.occurrences, now=now, window_days=window_days)
    if len(active) < repeat_threshold:
        return False, "below_threshold"
    if record.muted_until is not None and now < record.muted_until:
        return False, "muted_after_reject"
    if max_proposals_per_week <= 0 or proposals_this_week >= max_proposals_per_week:
        return False, "weekly_cap_reached"
    if record.last_proposed_at is not None:
        # 同一模式在最近一次提议后需要再累积至少一个新阈值窗口才允许再次提议
        since_last = [at for at in active if at > record.last_proposed_at]
        if len(since_last) < repeat_threshold:
            return False, "already_proposed_for_cycle"
    return True, ""


__all__ = [
    "REJECT_MUTE_DAYS",
    "WEEK_DAYS",
    "CapabilityKind",
    "CommissionSignature",
    "PatternRecord",
    "can_propose",
    "compute_fingerprint",
    "compute_muted_until",
    "is_eligible_sample",
    "pattern_id_for",
    "plugin_id_for",
    "proposals_in_recent_week",
    "prune_occurrences",
]
