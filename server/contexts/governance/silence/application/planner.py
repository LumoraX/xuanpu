"""``SilencePlanner`` 的真实现（设计稿第 5.2 节）：读主人的设置、静默时段与时区，交给 ``plan_wait``。

它在 ``GovernedGate.decide`` 里被调（判定还没落库），所以只读不写；存储、通知线、主人资料抛的错照常
往外抛（判定失败，不当成「不等」）。「能等」的条件先判（不做 IO），不能等的不读任何东西。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.governance.silence.domain.plan import QuietHours, SilenceLimits, plan_wait
from server.kernel.gate.policy import needs_silence

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.contexts.governance.silence.domain.settings import SilenceSettings
    from server.kernel.config_sections.v2_silence import SilenceSection
    from server.kernel.gate.ports import GateRequest, SilencePlan
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope



def limits_of(section: SilenceSection) -> SilenceLimits:
    """配置段 → 领域的几条线。"""
    return SilenceLimits(deadline_margin=timedelta(hours=section.deadline_margin_hours),
                         remind_before=timedelta(hours=section.remind_before_hours),
                         min_wait=timedelta(minutes=section.min_wait_minutes))


async def quiet_hours(scope: Scope, notifier: Notifier, profiles: OwnerProfiles) -> QuietHours:
    """主人的静默时段（通知设置）与时区（主人资料）。"""
    settings = await notifier.settings(scope)
    tz = ZoneInfo((await profiles.profile(scope)).timezone)
    return QuietHours(tz, settings.quiet_start, settings.quiet_end)


class SettingsSilencePlanner:
    """久不回规划：读设置 + ``plan_wait``。"""

    def __init__(self, *, settings: Callable[[Scope], Awaitable[SilenceSettings]],
                 notifier: Callable[[], Notifier], profiles: Callable[[], OwnerProfiles],
                 limits: SilenceLimits) -> None:
        """注入设置的读法、通知线与主人资料（延迟取）、几条线。"""
        self._settings = settings
        self._notifier = notifier
        self._profiles = profiles
        self._limits = limits

    async def plan(self, request: GateRequest, *, now: datetime) -> SilencePlan | None:
        """能等交回等到几点、几点提醒；不能等交回 None。"""
        if not needs_silence(request, pending_unknown=False, grant=None):
            return None
        settings = await self._settings(request.scope)
        if not settings.enabled:
            return None
        quiet = await quiet_hours(request.scope, self._notifier(), self._profiles())
        return plan_wait(request, now=now, settings=settings, limits=self._limits, quiet=quiet)


__all__ = ["SettingsSilencePlanner", "limits_of", "quiet_hours"]
