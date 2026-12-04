"""通知的事件模型（L11 设计稿第 4 节）：导入本模块即登记。

L3 的概览投影订阅前三条（``NotificationPosted``、``NotificationMerged``、``NotificationRead``），
字段名与 ``tests/server/experience_v1/conftest.py`` 的镜像模型逐字一致；L8 订阅
``SettingsChanged`` 改排晨报。第 3 波（契约稿第 9.4、10.2 节）：``DeliveryFinished.channel``
加 ``web_push``；加 ``PushSubscribed``、``PushUnsubscribed``（发出者 N6，不上舞台）。
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 —— pydantic 运行时解析
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.events.registry import event_type
from server.kernel.scope import Compartment, Label

NOTIFY_LABEL = Label(Compartment.private(), "inferred")
"""通知与投递记录的标签：管家的话，不是主人说的，也不是外部原文。"""


@event_type("notify.NotificationPosted")
class NotificationPosted(BaseModel):
    """一条通知存下了（送达或推迟）；``outcome`` 是 ``delivered`` / ``deferred``。"""

    model_config = ConfigDict(extra="forbid")

    notification_id: str
    kind: str
    urgency: str
    title: str
    ref: str | None
    proactive: bool
    outcome: str
    at: datetime


@event_type("notify.NotificationMerged")
class NotificationMerged(BaseModel):
    """同类的新内容并进了一条未读通知；``merged_count`` 是并后的总条数。"""

    model_config = ConfigDict(extra="forbid")

    notification_id: str
    merged_count: int
    at: datetime


@event_type("notify.NotificationRead")
class NotificationRead(BaseModel):
    """主人把这些通知标为已读（只列确实从未读变成已读的）。"""

    model_config = ConfigDict(extra="forbid")

    notification_ids: list[str]


@event_type("notify.DeliveryFinished")
class DeliveryFinished(BaseModel):
    """一次离开页面的投递结束；合并邮件的 ``notification_id`` 填投递号（``quiet-...``）。"""

    model_config = ConfigDict(extra="forbid")

    notification_id: str
    channel: Literal["email", "self_message", "web_push"]
    outcome: Literal["done", "failed", "unknown"]
    error_code: str | None


@event_type("notify.SettingsChanged")
class SettingsChanged(BaseModel):
    """主人改了通知设置；带改后的晨报时间、静默时段与每天次数（``HH:MM`` 字符串）。"""

    model_config = ConfigDict(extra="forbid")

    brief_time: str
    quiet_start: str
    quiet_end: str
    daily_limit: int


@event_type("notify.PushSubscribed")
class PushSubscribed(BaseModel):
    """主人在一个浏览器上订阅了推送；只记主机名与 ≤ 40 字的浏览器提示，不记完整端点与密钥。"""

    model_config = ConfigDict(extra="forbid")

    subscription_id: str
    endpoint_host: str
    ua_hint: str = Field(max_length=40)


@event_type("notify.PushUnsubscribed")
class PushUnsubscribed(BaseModel):
    """一个推送订阅没了：主人退订、推送服务说已失效（``gone``）或过期。"""

    model_config = ConfigDict(extra="forbid")

    subscription_id: str
    reason: Literal["owner", "gone", "expired"]
