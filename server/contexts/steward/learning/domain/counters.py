"""不含内容的本机匿名改进计数纯规则。

规则（E2 设计稿第 2、5.1、6.4 节）：
- 仅维护六个纯整数桶，绝不记录任何对话文本、人名、文件名或实体 id；
- 落库字典在写入前必须通过 ``validate_counts_body`` 校验：所有叶子值只能是严格 ``int``
  （不含 ``bool``）或合法的 ISO 8601 时间戳（仅限 ``updated_at``），否则抛 ``ValueError``；
- 所有计数只存在主人自己的 ``steward.anonymous_counts`` 集合里，零外传。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

CounterBucket = Literal[
    "repeated_instructions",
    "dismissed_reminders",
    "undo_triggered",
    "corrections_made",
    "proposals_accepted",
    "proposals_rolled_back",
]
"""允许累加的六个纯整数计数桶名称。"""

COUNTER_KEYS: tuple[CounterBucket, ...] = (
    "repeated_instructions",
    "dismissed_reminders",
    "undo_triggered",
    "corrections_made",
    "proposals_accepted",
    "proposals_rolled_back",
)
"""全部六个计数桶的固定键序。"""

_ALLOWED_KEYS = frozenset((*COUNTER_KEYS, "updated_at"))


@dataclass(frozen=True)
class AnonymousCounts:
    """本机匿名改进计数快照（全整数桶 + 更新时间戳）。"""

    repeated_instructions: int = 0
    dismissed_reminders: int = 0
    undo_triggered: int = 0
    corrections_made: int = 0
    proposals_accepted: int = 0
    proposals_rolled_back: int = 0
    updated_at: datetime | None = None

    def to_body(self) -> dict[str, Any]:
        """序列化为待落库字典并通过零内容守卫校验。"""
        body: dict[str, Any] = {
            "repeated_instructions": self.repeated_instructions,
            "dismissed_reminders": self.dismissed_reminders,
            "undo_triggered": self.undo_triggered,
            "corrections_made": self.corrections_made,
            "proposals_accepted": self.proposals_accepted,
            "proposals_rolled_back": self.proposals_rolled_back,
            "updated_at": None if self.updated_at is None else self.updated_at.astimezone(UTC).isoformat(),
        }
        validate_counts_body(body)
        return body

    @classmethod
    def from_body(cls, body: Mapping[str, Any]) -> AnonymousCounts:
        """从存储文档正文还原，先过零内容守卫校验。"""
        validate_counts_body(body)
        raw_at = body.get("updated_at")
        updated = None if raw_at is None else datetime.fromisoformat(raw_at)
        return cls(
            repeated_instructions=body["repeated_instructions"],
            dismissed_reminders=body["dismissed_reminders"],
            undo_triggered=body["undo_triggered"],
            corrections_made=body["corrections_made"],
            proposals_accepted=body["proposals_accepted"],
            proposals_rolled_back=body["proposals_rolled_back"],
            updated_at=updated,
        )


def increment_bucket(
    counts: AnonymousCounts,
    bucket: CounterBucket,
    *,
    now: datetime,
    delta: int = 1,
) -> AnonymousCounts:
    """将指定桶累加 ``delta``（必须为正整数）并刷新 ``updated_at``。"""
    if bucket not in COUNTER_KEYS:
        raise ValueError(f"未知的匿名计数桶：{bucket!r}")
    if type(delta) is not int or delta <= 0:
        raise ValueError(f"计数增量必须是正整数：{delta!r}")
    current: int = getattr(counts, bucket)
    return replace(counts, **{bucket: current + delta}, updated_at=now)


def validate_counts_body(body: Mapping[str, Any]) -> None:
    """严格校验待落库的匿名计数字典不含任何自由文本或实体 id。

    Raises:
        ValueError: 存在未知键、非严格整数桶值、负值、非 ISO 时间戳字符串或嵌套容器。
    """
    keys = set(body.keys())
    unknown = keys - _ALLOWED_KEYS
    if unknown:
        raise ValueError(f"匿名计数含不允许的字段：{sorted(unknown)}")
    for bucket in COUNTER_KEYS:
        if bucket not in body:
            raise ValueError(f"匿名计数缺少必需的桶：{bucket}")
        val = body[bucket]
        # bool 是 int 的子类，必须用 type(...) is int 严格排除
        if type(val) is not int or val < 0:
            raise ValueError(f"匿名计数桶 {bucket} 必须是非负整数，收到 {val!r}")
    raw_at = body.get("updated_at")
    if raw_at is not None:
        if not isinstance(raw_at, str) or not _is_iso_timestamp(raw_at):
            raise ValueError(f"updated_at 必须是 ISO 时间戳或 None，收到 {raw_at!r}")


def _is_iso_timestamp(value: str) -> bool:
    """校验字符串是合法且带日期与时间的 ISO 8601 时间戳。"""
    if "T" not in value and " " not in value:
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


__all__ = [
    "COUNTER_KEYS",
    "AnonymousCounts",
    "CounterBucket",
    "increment_bucket",
    "validate_counts_body",
]
