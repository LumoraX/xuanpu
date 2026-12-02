"""L3 真实现 ``StreamPresence`` 跑在线状态契约。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from server.kernel.events.presence import StreamPresence
from tests.contracts.events_suite import PresenceContract

if TYPE_CHECKING:
    from server.kernel.events.ports import PresenceTracker


class TestStreamPresence(PresenceContract):
    """用可变时钟驱动；契约里的「关掉页面」= 断开且 60 秒宽限已过。"""

    def make_presence(self) -> PresenceTracker:
        """造在线状态，时钟取 ``self.now``。"""
        self.now = datetime(2026, 11, 30, tzinfo=UTC)
        return StreamPresence(now=lambda: self.now)

    async def connect(self, presence: PresenceTracker, owner_id: str, at: datetime) -> None:
        """时钟拨到 ``at`` 后打开一条流。"""
        assert isinstance(presence, StreamPresence)
        self.now = at
        presence.connect(owner_id, at)

    async def disconnect(self, presence: PresenceTracker, owner_id: str, at: datetime) -> None:
        """断开后时钟拨到宽限之外，页面算关了。"""
        assert isinstance(presence, StreamPresence)
        presence.disconnect(owner_id, at)
        self.now = at + timedelta(seconds=61)
