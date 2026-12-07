"""口头纠偏的纯规则：四类信号分类、单次修正与泛化规则区分、同身份脏数据残留判定。

本模块不碰任何 IO。同身份判定规则与 ``evals/harness/metrics.py::_identity`` 保持一致：
断言按 ``(kind, subject, predicate)``、提醒按 ``(kind, text)``、日程按 ``(kind, title, start_date)``、
待办按 ``(kind, title)``。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.learning.events import CorrectionKind

RecordKind = Literal["event", "todo", "assertion", "reminder"]
"""纠偏守卫覆盖的四类记录。"""

_GENERAL_MARKERS: tuple[str, ...] = (
    "以后",
    "每次",
    "默认",
    "总是",
    "都按",
    "一律",
    "今后",
    "往后",
    "别再",
    "不要再",
    "都指",
    "都用",
    "别超过",
    "不要超过",
    "always",
    "from now on",
    "by default",
    "every time",
    "never again",
)
"""表明主人在立长期规则而非临时单次改动的泛化词。"""

_REFERENT_MARKERS: tuple[str, ...] = (
    "不是",
    "认错了",
    "指的是",
    "都指",
    "是那个",
    "不是那个",
    "wrong person",
    "not ",
    "i meant",
)
_SCHEDULE_MARKERS: tuple[str, ...] = (
    "改到",
    "挪到",
    "推迟到",
    "提前到",
    "上午那个删",
    "下午那个删",
    "改期",
    "reschedule",
    "move to",
    "moved to",
)
_TODO_MARKERS: tuple[str, ...] = (
    "同一件事",
    "合起来",
    "合并",
    "记了两遍",
    "留一条",
    "重复了",
    "两条待办",
    "merge",
    "duplicate",
    "same task",
)
_PREFERENCE_MARKERS: tuple[str, ...] = (
    "晨报",
    "周报",
    "要点式",
    "长段落",
    "别超过",
    "不要超过",
    "简短点",
    "bullet",
    "concise",
    "brief",
)

_KEY_SAFE = re.compile(r"^[a-z0-9_.-]+$")


@dataclass(frozen=True)
class RecordSnapshot:
    """供脏数据残留检查使用的一条记录视图。"""

    kind: RecordKind
    record_id: str
    live: bool
    identity: tuple[str, ...]


def normalize_text(text: str) -> str:
    """文本归一：NFKC、去首尾空白、``casefold``。"""
    return unicodedata.normalize("NFKC", text).strip().casefold()


def has_generalization_marker(owner_text: str) -> bool:
    """判断主人原话是否包含泛化时间或条件词（「以后」「每次」「默认」「always」等）。"""
    lowered = normalize_text(owner_text)
    if not lowered:
        return False
    return any(marker in lowered for marker in _GENERAL_MARKERS)


def classify_correction(owner_text: str) -> CorrectionKind | None:
    """按关键词识别主人口头纠偏的四大高频类别；未命中返回 ``None``。

    优先级：合并重复/待办 → 称呼/改人 → 日程改时间 → 习惯偏好（仅在同时含泛化词或明确风格词时命中）。
    """
    lowered = normalize_text(owner_text)
    if not lowered:
        return None
    if any(m in lowered for m in _TODO_MARKERS):
        return "todo"
    if _looks_like_referent_correction(lowered):
        return "referent"
    if any(m in lowered for m in _SCHEDULE_MARKERS):
        return "schedule"
    if has_generalization_marker(lowered) or any(m in lowered for m in _PREFERENCE_MARKERS):
        return "preference"
    return None


def _looks_like_referent_correction(lowered: str) -> bool:
    """判断是否属于「改人/认错称呼」纠偏，避免把普通否定句误判为改人。"""
    if any(m in lowered for m in ("认错了", "指的是", "都指", "wrong person", "i meant")):
        return True
    return ("不是" in lowered and "是" in lowered and not any(m in lowered for m in _SCHEDULE_MARKERS))


def should_persist_preference(
    kind: CorrectionKind,
    owner_text: str,
    *,
    has_alias_binding: bool = False,
    explicit_persist: bool | None = None,
) -> bool:
    """严格区分「单次修正」与「长期偏好规则」。

    规则（E2 设计稿第 7 节第 1 问）：
    - ``preference``：主人在改习惯偏好，必须沉淀长期 ``pref.*`` 断言；
    - ``referent``：原话含泛化词，或显式给出称呼消歧绑定（如老张 → 张伟）时沉淀指代偏好；
    - ``schedule`` / ``todo``：仅当原话含泛化词时才沉淀偏好；即使调用方误传
      ``explicit_persist=True``，无泛化词的单次改期/合并也绝不写假偏好。
    """
    if kind == "preference":
        return True
    generalized = has_generalization_marker(owner_text)
    if kind == "referent":
        if generalized or has_alias_binding:
            return True
        return bool(explicit_persist) and _looks_like_referent_correction(normalize_text(owner_text))
    # schedule / todo：必须原话里有泛化词，防止单次改期误写成永久偏好
    if not generalized:
        return False
    return True if explicit_persist is None else explicit_persist


def build_preference_predicate(
    kind: CorrectionKind,
    *,
    alias_name: str | None = None,
    explicit_predicate: str | None = None,
    summary: str = "",
) -> str:
    """构造合法的 ``pref.*`` 偏好谓词。

    - 显式给出 ``pref.`` 开头的谓词时做安全归一化后沿用；
    - 改人/称呼消歧用 ``pref.referent.<规范化称呼>``；
    - 其余习惯纠偏用 ``pref.learning.<slug>``。
    """
    if explicit_predicate:
        cleaned = _slug_predicate(explicit_predicate)
        return cleaned if cleaned.startswith("pref.") else f"pref.{cleaned}"
    if kind == "referent" and alias_name and alias_name.strip():
        return f"pref.referent.{_token_for_key(alias_name)}"
    topic = _token_for_key(summary or kind)
    return f"pref.learning.{kind}.{topic}"


def _slug_predicate(raw: str) -> str:
    """把显式谓词清洗为小写的合法段路径；含非 ASCII 时做稳定短哈希后缀。"""
    normalized = unicodedata.normalize("NFKC", raw).strip().lower().replace(" ", "_")
    if _KEY_SAFE.fullmatch(normalized):
        return normalized
    ascii_part = re.sub(r"[^a-z0-9_.-]+", "_", normalized).strip("._-")
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return f"{ascii_part}_{digest}" if ascii_part else f"item_{digest}"


def _token_for_key(raw: str) -> str:
    """把中文或英文短语转成稳定的短谓词键片段（保留 ASCII 词并附加短哈希防撞键）。"""
    normalized = normalize_text(raw)
    ascii_part = re.sub(r"[^a-z0-9]+", "_", normalized).strip("_")[:24]
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]
    return f"{ascii_part}_{digest}" if ascii_part else f"k_{digest}"


def start_date_iso(value: str | datetime) -> str:
    """提取日程开始日期的 ISO 字符串（与 ``evals/harness/metrics.py::_start_date`` 一致）。"""
    if isinstance(value, datetime):
        return value.date().isoformat()
    try:
        return datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        return value


def record_identity(
    kind: RecordKind,
    *,
    title: str = "",
    start: str | datetime = "",
    subject: str = "",
    predicate: str = "",
    text: str = "",
) -> tuple[str, ...]:
    """计算一条记录的身份键（同身份两条都活跃即为重复脏数据）。"""
    if kind == "assertion":
        return (kind, subject, predicate)
    if kind == "reminder":
        return (kind, text)
    if kind == "event":
        return (kind, title, start_date_iso(start))
    return (kind, title)


def find_duplicate_identities(
    records: Sequence[RecordSnapshot],
) -> dict[tuple[str, ...], list[str]]:
    """找出所有同身份存在 2 条及以上活跃记录的组，交回 ``identity -> [record_id, ...]``。"""
    live_records = [r for r in records if r.live]
    counts = Counter(r.identity for r in live_records)
    duplicates: dict[tuple[str, ...], list[str]] = {}
    for record in live_records:
        if counts[record.identity] > 1:
            duplicates.setdefault(record.identity, []).append(record.record_id)
    return duplicates


__all__ = [
    "RecordKind",
    "RecordSnapshot",
    "build_preference_predicate",
    "classify_correction",
    "find_duplicate_identities",
    "has_generalization_marker",
    "normalize_text",
    "record_identity",
    "should_persist_preference",
    "start_date_iso",
]
