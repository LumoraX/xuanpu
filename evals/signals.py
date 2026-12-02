"""只含计数的改进信号（设计稿第 5 节「改进信号」）。

产品目标：团队改进管家，平时只看不含内容的计数。这里只用事件的 ``owner_id``、``type``、``at``、
``actor``，**不读事件的载荷**（``tests/evals/test_static.py`` 用语法树核对本模块里不出现那个字段名），
按主人、按主人当地的日子计数。

第一版的信号：被关掉的关注、撤回、跟进、匠人失败、闸门拒绝。产品目标举的「主人重复交代了几次」
要管家先认出重复，第一版没有对应事件，留到第 4 波 E2。这里只给定义与离线计算函数，生产上的汇总
在第 2 波 I3 接。
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Protocol
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import date, datetime

    from server.kernel.scope import Actor

SIGNAL_TYPES: Mapping[str, str] = {
    "steward.ConcernDismissed": "concern_dismissed",
    "governance.UndoPerformed": "undo",
    "steward.FollowUpNudged": "follow_up",
    "workshop.JobFailed": "job_failed",
    "governance.GateDenied": "gate_denied",
}
"""事件类型 → 信号名。``governance.GateDenied`` 要 L6 另发（见设计稿第 8 节契约变更请求）。"""


class EventLike(Protocol):
    """计数只看得到的四样：谁的、什么类型、什么时候、谁做的。"""

    @property
    def owner_id(self) -> str:
        """主人。"""
        ...

    @property
    def type(self) -> str:
        """事件类型。"""
        ...

    @property
    def at(self) -> datetime:
        """发生时间（带时区）。"""
        ...

    @property
    def actor(self) -> Actor:
        """执行者。"""
        ...


def count_signals(events: Iterable[EventLike], *, timezone: str
                  ) -> dict[tuple[str, date], dict[str, int]]:
    """按（主人，当地日期）数各信号的次数；不认识的事件类型不计。

    ``timezone`` 是 IANA 时区名；时间不带时区抛 ``ValueError``。
    """
    zone = ZoneInfo(timezone)
    counts: dict[tuple[str, date], dict[str, int]] = defaultdict(dict)
    for event in events:
        name = SIGNAL_TYPES.get(event.type)
        if name is None:
            continue
        if event.at.tzinfo is None:
            raise ValueError(f"事件时间不带时区：{event.type}")
        key = (event.owner_id, event.at.astimezone(zone).date())
        counts[key][name] = counts[key].get(name, 0) + 1
    return dict(counts)


__all__ = ["SIGNAL_TYPES", "EventLike", "count_signals"]
