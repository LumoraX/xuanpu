"""事件：信封、登记、读取与订阅的端口。"""

from __future__ import annotations

from server.kernel.events.envelope import EventAppender, EventEnvelope

__all__ = ["EventAppender", "EventEnvelope"]
