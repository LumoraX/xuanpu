"""测试专用的事件类型与假在线状态。

``test.Happened``、``test.Linked`` 只给测试用，导入本模块即登记；业务事件由各上下文自己的
``events.py`` 登记，W0b 不定义任何业务事件。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from datetime import datetime

    from server.kernel.scope import Scope


@event_type("test.Happened")
class Happened(BaseModel):
    """测试用事件：带一个可选计数，缺省为 0。"""

    model_config = ConfigDict(extra="forbid")

    k: int = 0


@event_type("test.Linked")
class Linked(BaseModel):
    """测试用事件：必须带一个待办 id。"""

    model_config = ConfigDict(extra="forbid")

    todo_id: str


class FakePresence:
    """内存版在线状态：按主人记「页面开着没有」与最后一次见到的时间。

    ``online`` 是起始时在线的主人；``last_seen`` 是起始时各主人最后一次见到的时间。测试用
    ``connect`` / ``disconnect`` 改状态。
    """

    def __init__(self, online: Iterable[str] = (),
                 last_seen: Mapping[str, datetime] | None = None) -> None:
        """记录起始在线的主人与最后见到的时间。"""
        self._online: set[str] = set(online)
        self._last_seen: dict[str, datetime] = dict(last_seen or {})

    def connect(self, owner_id: str, at: datetime) -> None:
        """主人打开了页面：记为在线，最后见到时间更新为 ``at``。"""
        self._online.add(owner_id)
        self._last_seen[owner_id] = at

    def disconnect(self, owner_id: str, at: datetime) -> None:
        """主人关掉了页面：记为离线，最后见到时间更新为 ``at``。"""
        self._online.discard(owner_id)
        self._last_seen[owner_id] = at

    async def online(self, scope: Scope) -> bool:
        """这位主人的页面开着没有。"""
        return scope.owner_id in self._online

    async def last_seen(self, scope: Scope) -> datetime | None:
        """这位主人最后一次被见到的时间；从没见过返回 None。"""
        return self._last_seen.get(scope.owner_id)
