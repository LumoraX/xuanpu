"""通知端口的假实现（规范第 7.3 节）：记下每一条的 ``RecordingNotifier`` 与 ``FakeTransactionalMail``。

``RecordingNotifier`` 照 ``server.kernel.notify.ports`` 模块文档串里写定的规则做（L11 的真实现同样
照它）：是否主动按 ``kind`` 与 ``ref`` 判定、不信调用方；静默时段只推迟主动的，但晨报到点照常送达
（时刻是主人选的），主人交代过的也照常送达；每天的上限只数主动且不是晨报的。时钟必须注入（不用
真实时间，测试结果不随钟点变）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from ulid import ULID

from server.kernel.notify.ports import Notification, NotifyOutcome, NotifySettings
from tests.fakes.owner import FakeOwnerProfiles

if TYPE_CHECKING:
    from datetime import date

    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from tests.fakes.clock import Clock

DEFAULT_SETTINGS = NotifySettings(time(8), time(22), time(8), 3)
"""产品目标里的默认：8 点晨报，22 点到 8 点静默，每天 3 条主动提醒。"""

OWNER_COMMISSIONED = frozenset({"result", "decision", "follow_up", "reminder"})
"""带了 ``ref`` 才算主人交代过的 kind：回报、等主人定的事、跟进、主人设的提醒。"""


def is_proactive(notification: Notification) -> bool:
    """按 kind 判定是否主动：只有主人交代过的 kind 且带 ``ref`` 才不算；调用方说主动就照算。"""
    commissioned = notification.kind in OWNER_COMMISSIONED and notification.ref is not None
    return notification.proactive or not commissioned


def counts_toward_limit(notification: Notification) -> bool:
    """这条是否占每天的名额：主动的才占，晨报不占。"""
    return notification.kind != "brief" and is_proactive(notification)


class RecordingNotifier:
    """记下每一条通知的假通知线。"""

    def __init__(self, settings: NotifySettings = DEFAULT_SETTINGS, *, clock: Clock,
                 profiles: OwnerProfiles | None = None) -> None:
        """设置、时钟（必须注入）与主人资料（取时区，缺省 ``FakeOwnerProfiles()``）。"""
        self._settings = settings
        self._clock = clock
        self._profiles: OwnerProfiles = profiles or FakeOwnerProfiles()
        self._counted: dict[tuple[str, date], int] = {}
        self.sent: list[tuple[str, Notification, NotifyOutcome]] = []

    async def _local_now(self, scope: Scope) -> tuple[date, time]:
        """主人本地的日期与时刻。"""
        zone = ZoneInfo((await self._profiles.profile(scope)).timezone)
        local = self._clock.now.astimezone(zone)
        return local.date(), local.time()

    async def notify(self, scope: Scope, notification: Notification) -> NotifyOutcome:
        """按静默时段与每日上限决定送达还是推迟，并记下来。"""
        today, now = await self._local_now(scope)
        counted = counts_toward_limit(notification)
        key = (scope.owner_id, today)
        status: Literal["delivered", "deferred"] = "delivered"
        reason = ""
        held_by_quiet = is_proactive(notification) and notification.kind != "brief"
        if self._settings.in_quiet_hours(now) and held_by_quiet:
            status, reason = "deferred", "quiet_hours"
        elif counted and self._counted.get(key, 0) >= self._settings.daily_limit:
            status, reason = "deferred", "daily_limit"
        elif counted:
            self._counted[key] = self._counted.get(key, 0) + 1
        outcome = NotifyOutcome(status, f"ntf_{ULID()}", reason)
        self.sent.append((scope.owner_id, notification, outcome))
        return outcome

    async def remaining_today(self, scope: Scope) -> int:
        """今天（主人本地）还剩几个名额。"""
        today, _ = await self._local_now(scope)
        return max(0, self._settings.daily_limit - self._counted.get((scope.owner_id, today), 0))

    async def settings(self, scope: Scope) -> NotifySettings:
        """通知设置（假实现所有主人共用一份）。"""
        return self._settings

    def delivered(self, owner_id: str) -> list[Notification]:
        """某位主人收到（送达）的通知，按发出先后。"""
        return [n for owner, n, outcome in self.sent
                if owner == owner_id and outcome.status == "delivered"]


@dataclass(frozen=True)
class SentMail:
    """``FakeTransactionalMail`` 记下的一封信。"""

    to: str
    subject: str
    body: str
    purpose: str


class FakeTransactionalMail:
    """只记下来的事务邮件。"""

    def __init__(self) -> None:
        """空信箱。"""
        self.sent: list[SentMail] = []

    async def send(self, to: str, subject: str, body: str, *,
                   purpose: Literal["verify_email", "reset_password", "invite"]) -> None:
        """记下一封；收件人不像邮箱抛 ``ValueError``。"""
        if "@" not in to.strip("@"):
            raise ValueError(f"收件人 {to!r} 不像邮箱")
        self.sent.append(SentMail(to, subject, body, purpose))
