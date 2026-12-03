"""撞车检测：日程两两比较，报重叠与间隔过紧。纯代码判定，不调模型。

语义与 ``AgendaApi.conflicts`` 的冻结契约一致：按 ``(start, ref)`` 排序后两两比较，
``first_ref`` 是先开始的那条；后一条开始早于前一条结束为 ``overlap``；否则间隔小于阈值为
``tight``（背靠背间隔 0 也算），间隔按整分钟向下取整。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from server.contexts.agenda.api import Conflict
from server.contexts.agenda.domain.errors import AgendaRuleError

if TYPE_CHECKING:
    from collections.abc import Iterable

_MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Slot:
    """参与撞车比较的一段时间：日程的引用（本地 id 或外部引用）与起止。"""

    ref: str
    start: datetime
    end: datetime


def _compare(first: Slot, second: Slot, tight: timedelta) -> Conflict | None:
    """比较一对日程（``first`` 先开始）：重叠、过紧，或不撞（返回 None）。"""
    if second.start < first.end:
        return Conflict("overlap", first.ref, second.ref, None)
    gap = second.start - first.end
    if gap < tight:
        # 整除 timedelta 得到向下取整的整分钟数
        return Conflict("tight", first.ref, second.ref, gap // _MINUTE)
    return None


def detect_conflicts(slots: Iterable[Slot], tight_minutes: int) -> list[Conflict]:
    """两两比较一组日程，按 ``(先开始那条的序号, 后一条的序号)`` 输出撞车。

    Args:
        slots: 参与比较的日程；调用方已去掉全天、已取消、标为空闲的。
        tight_minutes: 过紧阈值（分钟）；间隔小于它算过紧，0 表示不报过紧。

    Raises:
        AgendaRuleError: 阈值为负数。
    """
    if tight_minutes < 0:
        raise AgendaRuleError("过紧阈值不能是负数")
    ordered = sorted(slots, key=lambda slot: (slot.start, slot.ref))
    tight = timedelta(minutes=tight_minutes)
    found: list[Conflict] = []
    for index, first in enumerate(ordered):
        for second in ordered[index + 1:]:
            conflict = _compare(first, second, tight)
            if conflict is not None:
                found.append(conflict)
    return found


def involving(conflicts: Iterable[Conflict], ref: str) -> list[Conflict]:
    """牵涉某条日程的撞车，保持原顺序。"""
    return [c for c in conflicts if ref in (c.first_ref, c.second_ref)]


__all__ = ["Slot", "detect_conflicts", "involving"]
