"""事件：信封、登记、读取与订阅的端口。"""

from __future__ import annotations

from server.kernel.events.envelope import EventAppender, EventEnvelope
from server.kernel.events.ports import (
    EventHandlerRegistry,
    EventReader,
    EventSubscriber,
    PresenceTracker,
)
from server.kernel.events.registry import UnknownEventType, event_type, registered

__all__ = [
    "EventAppender",
    "EventEnvelope",
    "EventHandlerRegistry",
    "EventReader",
    "EventSubscriber",
    "PresenceTracker",
    "UnknownEventType",
    "event_type",
    "registered",
]
