"""Google 来源的统一入口：各类实现按能力拆在 calendar、tasks、reads 里，这里只再导出。"""

from __future__ import annotations

from plugins.connections.google.calendar import GoogleCalendar
from plugins.connections.google.reads import GoogleContacts, GoogleDocs, GoogleMail
from plugins.connections.google.tasks import GoogleTasks

__all__ = ["GoogleCalendar", "GoogleContacts", "GoogleDocs", "GoogleMail", "GoogleTasks"]
