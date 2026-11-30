"""持久定时端口：提醒、跟进、晨报都经它约定「到点叫我」。

规则：跨重启不丢；错过的时点在重启后补发一次，事件里带 ``late_by_seconds``；
每个时点只触发一次。到点时以 ``workflow.TimerFired`` 事件投出（见 ``events.py``）。
真实现归 L3，必须通过 ``tests/contracts/scheduler_suite.py``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from server.kernel.scope import Scope


@dataclass(frozen=True)
class Timer:
    """一个待触发的定时。"""

    key: str
    at: datetime
    topic: str
    payload: dict[str, Any]


class Scheduler(Protocol):
    """持久定时端口。"""

    async def schedule(self, scope: Scope, *, key: str, at: datetime, topic: str,
                       payload: Mapping[str, Any]) -> None:
        """登记一个定时；同一 (主人, key) 再调一次就是改期（时间与载荷都以后一次为准）。"""
        ...

    async def cancel(self, scope: Scope, *, key: str) -> bool:
        """取消；确实有这个定时返回 True，没有返回 False。"""
        ...

    async def pending(self, scope: Scope, *, topic: str | None = None) -> list[Timer]:
        """这位主人尚未触发的定时，按触发时间升序；可按 topic 过滤。"""
        ...
