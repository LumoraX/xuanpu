"""通知设置（L11 设计稿第 5.1 节）：模型 ``NotifyPreferences`` 与存取 ``PreferenceStore``。

设置存成文档 ``notify.settings`` / ``current``（标签 ``OWNER_LABEL``，是主人自己定的）；没有文档
时给默认值，不落库。改写与 ``notify.SettingsChanged`` 在同一个事务里提交，L8 据此改排晨报。
时区、语言、邮箱不存在这里，每次从主人档案取。
"""

from __future__ import annotations

from datetime import time
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.notify import events as _events  # noqa: F401  导入即登记 notify.*
from server.kernel.notify.ports import NotifySettings
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

COLLECTION = "notify.settings"
"""设置文档所在的集合。"""

DOC_ID = "current"
"""每位主人只有一份设置，文档 id 固定。"""

_HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"
"""``HH:MM``（24 小时制，两位数）。"""

_ATTEMPTS = 5
"""改写遇到版本冲突时的最多尝试次数。"""


def _parse_hhmm(value: str) -> time:
    """把已校验过的 ``HH:MM`` 换成 ``time``。"""
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


class NotifyPreferences(BaseModel):
    """主人的通知设置（不可变）。

    Attributes:
        brief_time: 晨报时刻（当地），默认 08:00。
        quiet_start: 静默开始，默认 22:00；可以跨午夜，与结束相等表示不静默。
        quiet_end: 静默结束，默认 08:00。
        daily_limit: 除晨报外每天主动找主人的上限，0–20，默认 3。
        email_enabled: 页面关着时发邮件，默认开。
        self_message_enabled: 发到主人自己的飞书，默认关。
        push_enabled: 第二版（N6）：页面关着时推送到主人登记过的浏览器，默认开；推送不生效时
            不出现在对外形状里，存储里也只在关掉时才写这个键（第一版的文档逐字不变）。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    brief_time: str = Field(default="08:00", pattern=_HHMM)
    quiet_start: str = Field(default="22:00", pattern=_HHMM)
    quiet_end: str = Field(default="08:00", pattern=_HHMM)
    daily_limit: int = Field(default=3, ge=0, le=20)
    email_enabled: bool = True
    self_message_enabled: bool = False
    push_enabled: bool = True

    def stored(self) -> dict[str, Any]:
        """存进文档的样子：``push_enabled`` 是缺省的开时不写（第一版写出的文档逐字不变）。"""
        return self.model_dump(exclude={"push_enabled"} if self.push_enabled else None)

    def to_settings(self) -> NotifySettings:
        """换成端口里的 ``NotifySettings``（时刻是 ``time``）。"""
        return NotifySettings(
            brief_local_time=_parse_hhmm(self.brief_time),
            quiet_start=_parse_hhmm(self.quiet_start),
            quiet_end=_parse_hhmm(self.quiet_end),
            daily_limit=self.daily_limit,
            push_enabled=self.push_enabled,
        )


class PreferenceStore:
    """按主人存取通知设置。"""

    def __init__(self, storage: Storage) -> None:
        """注入存储。"""
        self._storage = storage

    async def get(self, scope: Scope) -> NotifyPreferences:
        """读这位主人的设置；没有文档给默认值（不落库）。

        存着的文档不合模型时抛 ``ValidationError``（数据坏了要暴露，不悄悄回默认）。
        """
        doc = await self._storage.documents.get(scope, COLLECTION, DOC_ID)
        if doc is None:
            return NotifyPreferences()
        return NotifyPreferences.model_validate(doc.body)

    async def replace(self, scope: Scope, new: NotifyPreferences) -> NotifyPreferences:
        """整份换成 ``new``，同一事务追加 ``notify.SettingsChanged``，返回改之前的设置。

        带期望版本写；版本冲突时整个事务重来，连续 5 次冲突抛 ``VersionConflict``
        （改设置是主人的明确操作，不能悄悄丢）。
        """
        for _ in range(_ATTEMPTS):
            try:
                return await self._replace_once(scope, new)
            except VersionConflict:
                continue
        raise VersionConflict("通知设置被同时修改，请重试")

    async def _replace_once(self, scope: Scope, new: NotifyPreferences) -> NotifyPreferences:
        """一次事务：读旧值与版本、写新值、追加事件。"""
        async with self._storage.unit_of_work(scope) as uow:
            doc = await uow.documents.get(scope, COLLECTION, DOC_ID)
            old = NotifyPreferences() if doc is None else NotifyPreferences.model_validate(
                doc.body)
            await uow.documents.put(scope, COLLECTION, DOC_ID, new.stored(),
                                    label=OWNER_LABEL,
                                    expected_version=None if doc is None else doc.version)
            uow.events.append("notify.SettingsChanged", {
                "brief_time": new.brief_time,
                "quiet_start": new.quiet_start,
                "quiet_end": new.quiet_end,
                "daily_limit": new.daily_limit,
            }, label=OWNER_LABEL)
        return old
