"""飞书来源的统一入口：各类实现按能力拆在 calendar、tasks、reads、messages 里，这里只再导出。"""

from __future__ import annotations

from plugins.connections.feishu.calendar import FeishuCalendar
from plugins.connections.feishu.messages import FeishuMessages, FeishuSelfMessenger
from plugins.connections.feishu.reads import FeishuContacts, FeishuDocs, FeishuMail
from plugins.connections.feishu.tasks import FeishuTasks

__all__ = ["FeishuCalendar", "FeishuContacts", "FeishuDocs", "FeishuMail", "FeishuMessages",
           "FeishuSelfMessenger", "FeishuTasks"]
