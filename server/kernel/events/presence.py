"""在线状态的真实现：按主人数打开的事件流，断开后留一段宽限。

每位主人记打开的流数与最后一次开 / 关的时间。``online`` = 流数大于 0，或最后一次关闭距今
不到 ``grace_seconds``（刷新页面不算离线）。``connect`` / ``disconnect`` 由事件流接口在流
打开、关闭时同步调用，签名与测试假件 ``FakePresence`` 相同。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.events.ports import PresenceTracker
    from server.kernel.scope import Scope


@dataclass
class _OwnerState:
    """一位主人的在线记录。"""

    streams: int
    """现在打开着的流数。"""
    last_event_at: datetime
    """最后一次 connect / disconnect 的时间。"""


class StreamPresence:
    """按打开的事件流数判断主人在线；断开后 ``grace_seconds`` 内仍算在线。"""

    def __init__(self, *, now: Callable[[], datetime], grace_seconds: float = 60.0) -> None:
        """``now`` 是注入的时钟（带时区）；``grace_seconds`` 是断开后的宽限。"""
        self._now = now
        self._grace = timedelta(seconds=grace_seconds)
        self._owners: dict[str, _OwnerState] = {}

    def connect(self, owner_id: str, at: datetime) -> None:
        """主人打开了一条流。"""
        state = self._owners.get(owner_id)
        if state is None:
            self._owners[owner_id] = _OwnerState(1, at)
            return
        state.streams += 1
        state.last_event_at = at

    def disconnect(self, owner_id: str, at: datetime) -> None:
        """主人关掉了一条流；没有对应的 connect 抛 ``RuntimeError``。"""
        state = self._owners.get(owner_id)
        if state is None or state.streams <= 0:
            raise RuntimeError(f"主人 {owner_id} 没有打开的流，disconnect 没有对应的 connect")
        state.streams -= 1
        state.last_event_at = at

    async def online(self, scope: Scope) -> bool:
        """流数大于 0，或最后一次关闭距现在不到宽限，即在线。"""
        state = self._owners.get(scope.owner_id)
        if state is None:
            return False
        return state.streams > 0 or self._now() - state.last_event_at < self._grace

    async def last_seen(self, scope: Scope) -> datetime | None:
        """最后一次 connect / disconnect 的时间；从没见过返回 None。"""
        state = self._owners.get(scope.owner_id)
        return None if state is None else state.last_event_at


if TYPE_CHECKING:

    def _conforms(presence: StreamPresence) -> PresenceTracker:
        """静态检查：满足 ``PresenceTracker``。"""
        return presence
