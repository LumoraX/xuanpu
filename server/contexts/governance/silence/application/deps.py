"""盯守处理器共用的依赖与小工具：存储、闸门、通知、主人资料、定时、作用域签发、设置与时钟。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.governance.silence.domain.texts import lang_of
from server.kernel.scope import Actor

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime, tzinfo

    from server.contexts.governance.silence.domain.plan import SilenceLimits
    from server.contexts.governance.silence.domain.settings import SilenceSettings
    from server.contexts.governance.silence.domain.texts import Lang
    from server.kernel.gate.ports import Gate
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

HANDLER = "governance.silence"
"""处理器名，也是系统作用域的执行者 id（契约稿第 3.5 节 C28）。"""
DUE = "governance.silence_due"
REMIND = "governance.silence_remind"
SWEEP = "governance.silence_sweep"
TOPICS = (DUE, REMIND, SWEEP)
BUTLER = Actor("butler", "butler")


def due_key(decision_id: str) -> str:
    """到点定时的键。"""
    return f"silence:due:{decision_id}"


def remind_key(decision_id: str) -> str:
    """提醒定时的键。"""
    return f"silence:remind:{decision_id}"


SWEEP_KEY = "silence:sweep"


@dataclass(frozen=True)
class SilenceDeps:
    """盯守处理器的依赖（端口都是延迟取法）。"""

    storage: Callable[[], Storage]
    gate: Callable[[], Gate]
    notifier: Callable[[], Notifier]
    profiles: Callable[[], OwnerProfiles]
    scheduler: Callable[[], Scheduler]
    issuer: Callable[[], ScopeIssuer]
    settings: Callable[[Scope], Awaitable[SilenceSettings]]
    limits: SilenceLimits
    clock: Callable[[], datetime]

    async def system(self, owner_id: OwnerId) -> Scope:
        """本线的系统作用域。"""
        return await self.issuer().system(owner_id, actor_id=HANDLER)

    async def locale(self, scope: Scope) -> tuple[Lang, tzinfo]:
        """主人的语言与时区。"""
        profile = await self.profiles().profile(scope)
        return lang_of(profile.locale), ZoneInfo(profile.timezone)

    async def cancel_timers(self, scope: Scope, decision_id: str) -> None:
        """取消一件事的到点与提醒两个定时（没有也不要紧）。"""
        scheduler = self.scheduler()
        await scheduler.cancel(scope, key=due_key(decision_id))
        await scheduler.cancel(scope, key=remind_key(decision_id))

    async def arm(self, scope: Scope, topic: str, key: str, at: datetime,
                  decision_id: str) -> None:
        """登记（或改期）一个本线的定时。"""
        await self.scheduler().schedule(scope, key=key, at=at, topic=topic,
                                        payload={"decision_id": decision_id})


__all__ = ["BUTLER", "DUE", "HANDLER", "REMIND", "SWEEP", "SWEEP_KEY", "TOPICS", "SilenceDeps",
           "due_key", "remind_key"]
