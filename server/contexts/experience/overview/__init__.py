"""概览板：今天、等我、在办、通知四块，各取各的。"""

from __future__ import annotations

from server.contexts.experience.overview.notifications import (
    COLLECTION,
    NOTIFICATIONS_HANDLER,
    NOTIFY_TYPES,
    NotificationProjection,
)
from server.contexts.experience.overview.service import BLOCKS, TITLE_MAX, OverviewService, short

__all__ = ["BLOCKS", "COLLECTION", "NOTIFICATIONS_HANDLER", "NOTIFY_TYPES", "TITLE_MAX",
           "NotificationProjection", "OverviewService", "short"]
