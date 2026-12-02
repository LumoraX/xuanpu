"""30 天真删：删文件时排一个定时，到点且文件仍是「已删」才真删。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.vault.application.service import VaultService
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.workflow.ports import Scheduler

__all__ = ["PURGE_TOPIC", "PurgeHandler", "PurgePlanner", "purge_key"]

PURGE_TOPIC = "vault.purge"
"""真删定时的 topic。"""


def purge_key(file_id: str) -> str:
    """一个文件的真删定时 key；重删改期，同一个 key。"""
    return f"{PURGE_TOPIC}:{file_id}"


class PurgePlanner:
    """排与取消真删定时。"""

    def __init__(self, scheduler: Scheduler, clock: Callable[[], datetime], days: int) -> None:
        """注入定时器、时钟与保留天数（``purge_after_days``）。"""
        self._scheduler = scheduler
        self._clock = clock
        self._days = days

    async def plan(self, scope: Scope, file_id: str, deleted_at: datetime) -> None:
        """在 ``deleted_at`` 之后 ``days`` 天排一次真删；已排过就改期。"""
        # 时点不早于现在：时钟与删除时刻不一致时也别排到过去
        at = max(deleted_at + timedelta(days=self._days), self._clock())
        await self._scheduler.schedule(scope, key=purge_key(file_id), at=at, topic=PURGE_TOPIC,
                                       payload={"file_id": file_id})

    async def unplan(self, scope: Scope, file_id: str) -> bool:
        """取消真删定时（恢复时用）；返回原来有没有。"""
        return await self._scheduler.cancel(scope, key=purge_key(file_id))


class PurgeHandler:
    """订阅 ``workflow.TimerFired``：到点复核后真删。"""

    def __init__(self, vault: VaultService, issuer: ScopeIssuer,
                 clock: Callable[[], datetime], days: int) -> None:
        """注入资料库、作用域签发器、时钟与保留天数。"""
        self._vault = vault
        self._issuer = issuer
        self._clock = clock
        self._days = days

    async def on_timer(self, envelope: EventEnvelope) -> None:
        """只认 ``vault.purge``；文件已没、已恢复或被重删而未到期都不动。

        主人不是 active 时签发抛 ``OwnerInactive``，不吞：定时事件留着，主人恢复后会重投。
        """
        if envelope.payload["topic"] != PURGE_TOPIC:
            return
        file_id = str(envelope.payload["payload"]["file_id"])
        scope = await self._issuer.system(envelope.owner_id, actor_id="vault.purge")
        try:
            info = await self._vault.info(scope, file_id)
        except NotFoundError:
            return  # 已经真删过了：要的结果已达成
        if info.deleted_at is None:
            return  # 已恢复
        if info.deleted_at + timedelta(days=self._days) > self._clock():
            return  # 重删过：新的定时会在新的时点触发
        await self._vault.purge(scope, file_id)
