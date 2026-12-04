"""通知的端口（规范第 7.3 节，真实现归 L11）。

计数规则（产品目标第 4、5 节）：

- 每天三次的上限只数 ``proactive=True`` 且 ``kind != "brief"`` 的；
- 晨报不占这三次，但它是没人交代的主动工作，快到月上限时由管家不发（L8 先问 ``UsageBudget``）；
- 主人自己设的提醒、交代过的事的回报、对主人承诺的跟进、等主人定的事，``proactive=False``，
  不计数，也不因月上限停；
- ``proactive`` 与 ``kind`` 不符时由通知线按 ``kind`` 校验，不信调用方。

「是否主动」的判定（L11 与假实现 ``tests/fakes/notify.py`` 都照此，L4、L8 发通知时照此填）：

- 只有这四种 kind 可以不算主动：``result``（交代过的事的回报）、``decision``（等主人定的事）、
  ``follow_up``（对主人承诺的跟进）、``reminder``（主人自己设的提醒）；而且必须带 ``ref``，指向那件
  委托、那条决定或那条提醒。缺了 ``ref`` 的一律按主动算；
- 其余 kind（``brief``、``concern`` 与不认识的）总算主动；
- 调用方填了 ``proactive=True`` 就按主动算（只会更严，不会更松）。

静默时段：主动的落在静默时段里推迟（``deferred``，``reason="quiet_hours"``），不占当天名额；例外是
晨报（``kind="brief"``）：它的时刻是主人自己选的，到点照常送达，不受静默时段影响——它仍算主动工作
（快到月上限时管家先问 ``UsageBudget``，不放行就不发），也仍不占每天的名额。不算主动的（上面四种、
带 ``ref``）在静默时段里照常送达（``delivered``）——主人设在 23 点的提醒就该 23 点响。先判静默，
再判每日上限。

「今天」与静默时段都按主人的时区算（``OwnerProfiles``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time  # noqa: TC003 —— get_type_hints 运行时解析
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from server.kernel.scope import Scope


@dataclass(frozen=True)
class Notification:
    """要告诉主人的一件事。

    Attributes:
        kind: ``brief``、``concern``、``result``、``reminder``、``decision``、``follow_up``……
        urgency: 打断主人，还是攒进摘要。
        title: 标题。
        body: 正文。
        ref: 指向委托、事项或决定。
        proactive: 没人交代、管家自己要说的。
        merge: 第二版加（契约稿第 9.4 节）：为假时不并进同一 ``(kind, ref)`` 的未读通知，照常
            计数与投递；缺省为真，第一版的调用方不传，行为不变。
    """

    kind: str
    urgency: Literal["interrupt", "digest"]
    title: str
    body: str
    ref: str | None
    proactive: bool
    merge: bool = True


@dataclass(frozen=True)
class NotifyOutcome:
    """一次通知的去向。

    Attributes:
        status: 送达、推迟、丢弃。
        notification_id: 通知号。
        reason: ``quiet_hours``、``daily_limit``、``merged``、``budget``……送达时为空串。
    """

    status: Literal["delivered", "deferred", "dropped"]
    notification_id: str
    reason: str


@dataclass(frozen=True)
class NotifySettings:
    """主人的通知设置。

    Attributes:
        brief_local_time: 晨报时刻（主人本地时间），默认 08:00。
        quiet_start: 静默开始，默认 22:00。
        quiet_end: 静默结束，默认 08:00；早于开始表示跨午夜。
        daily_limit: 每天主动提醒的上限，默认 3。
        push_enabled: 第二版加（契约稿第 9.4 节）：是否给已订阅的浏览器发推送，默认开。
    """

    brief_local_time: time
    quiet_start: time
    quiet_end: time
    daily_limit: int
    push_enabled: bool = True

    def __post_init__(self) -> None:
        """上限不能是负数。"""
        if self.daily_limit < 0:
            raise ValueError("每天的提醒上限不能是负数")

    def in_quiet_hours(self, local: time) -> bool:
        """本地时刻是否落在静默时段里（含开始、不含结束；开始等于结束表示不静默）。"""
        if self.quiet_start == self.quiet_end:
            return False
        if self.quiet_start < self.quiet_end:
            return self.quiet_start <= local < self.quiet_end
        return local >= self.quiet_start or local < self.quiet_end


class Notifier(Protocol):
    """通知主人。"""

    async def notify(self, scope: Scope, notification: Notification) -> NotifyOutcome:
        """发一条；按静默时段与每日上限决定送达、推迟还是丢弃。"""
        ...

    async def remaining_today(self, scope: Scope) -> int:
        """今天（主人本地）还能发几条计数的主动提醒。"""
        ...

    async def settings(self, scope: Scope) -> NotifySettings:
        """主人的通知设置。"""
        ...


class TransactionalMail(Protocol):
    """注册验证、找回口令这类事务邮件；收信人可能还不是主人，所以不带 Scope，不计数。"""

    async def send(self, to: str, subject: str, body: str, *,
                   purpose: Literal["verify_email", "reset_password", "invite"]) -> None:
        """发一封事务邮件。"""
        ...
