"""组合模块 ``notify``：通知（L11）：投递、静默时段与每日次数。

交出 ``Notifier``（``OwnerNotifier``）与 ``TransactionalMail``（``SmtpTransactionalMail``）；
登记两条命令、两条查询、``workflow.TimerFired`` 的投递处理器，以及就绪时的投递对账。
真实现在第一次用到时才造（存储、定时器等资源要等应用打开之后才有），端口交出的是转调它的薄外壳。没配
``v1.notify.smtp`` 时不发邮件（``email_available=false``），事务邮件抛 ``EmailNotConfiguredError``；
配了才要 ``SecretVault``（口令只以名字出现在配置里）。不声明迁移集合：本线只用通用文档与事件。

第二版推送（N6）：``push`` 组合模块按 ``push_subject`` 交出 ``PushHandle`` 时，这里按同一判断把它接进
通知线、渠道、投递处理器与设置视图，``notify.update_settings`` 换成带 ``push_enabled`` 的入参；
不生效时与第一版逐字相同。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, cast

from server.composition._clock import clock_of
from server.composition.push import push_subject
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.events.ports import PresenceTracker
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.models.ports import UsageBudget
from server.kernel.notify.channels import Channels
from server.kernel.notify.delivery import DELIVERY_HANDLER, DeliveryHandler
from server.kernel.notify.email import SmtpTransactionalMail, SmtpTransport
from server.kernel.notify.forms import NotifyServices, commands, queries
from server.kernel.notify.inbox import Inbox
from server.kernel.notify.notifier import OwnerNotifier
from server.kernel.notify.ports import Notifier, TransactionalMail
from server.kernel.notify.push.service import PushHandle
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler

if TYPE_CHECKING:
    from server.composition import Composer, Lazy
    from server.kernel.config_sections.notify import NotifySection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.notify.ports import Notification, NotifyOutcome, NotifySettings
    from server.kernel.scope import Scope

TIMER_FIRED = "workflow.TimerFired"


class _Built:
    """本线的真实现全家：第一次 ``get()`` 时造，之后复用。"""

    def __init__(self, composer: Composer, section: NotifySection, *, push: bool) -> None:
        """记下要用的端口（延迟取）与配置；``push`` 是第二版推送生效没有。"""
        self.section = section
        self._push: Lazy[PushHandle] | None = composer.require(PushHandle) if push else None
        self._storage = composer.require(Storage)
        self._profiles = composer.require(OwnerProfiles)
        self._budget = composer.require(UsageBudget)
        self._presence = composer.require(PresenceTracker)
        self._scheduler = composer.require(Scheduler)
        self._sources = composer.require(SourceDirectory)
        self._gate = composer.require(Gate)
        self._undo = composer.require(UndoRegistry)
        self._issuer = composer.require(ScopeIssuer)
        self._now = clock_of(composer)
        self._vault: Lazy[SecretVault] | None = (
            composer.require(SecretVault) if section.smtp is not None else None)
        self._link = section.public_base_url or _server_url(composer)
        self._parts: _Parts | None = None

    def get(self) -> _Parts:
        """造（或取已造好的）全套真实现。"""
        if self._parts is None:
            self._parts = self._build()
        return self._parts

    def _build(self) -> _Parts:
        """按配置与已打开的端口接起通知线、收件箱、渠道与投递处理器。"""
        smtp = self.section.smtp
        transport = None
        if smtp is not None and self._vault is not None:
            transport = SmtpTransport(smtp, self._vault.get())
        storage = self._storage.get()
        push = None if self._push is None else self._push.get().get()
        notifier = OwnerNotifier(
            storage=storage, profiles=self._profiles.get(), budget=self._budget.get(),
            presence=self._presence.get(), scheduler=self._scheduler.get(),
            sources=self._sources.get(), email_configured=transport is not None, now=self._now,
            push=push)
        channels = Channels(profiles=self._profiles.get(), transport=transport,
                            from_address=None if smtp is None else smtp.from_address,
                            sources=self._sources.get(),
                            public_base_url=self._link, push=push)
        handler = DeliveryHandler(
            storage=storage, issuer=self._issuer.get(), gate=self._gate.get(),
            presence=self._presence.get(), profiles=self._profiles.get(),
            scheduler=self._scheduler.get(), channels=channels, now=self._now)
        mail = SmtpTransactionalMail(
            transport, from_address="" if smtp is None else smtp.from_address)
        services = NotifyServices(notifier=notifier, inbox=Inbox(storage), undo=self._undo.get(),
                                  push=push)
        return _Parts(services, handler, mail)


LOCAL_URL = "http://localhost:8000"


def _server_url(composer: Composer) -> str:
    """邮件链接的缺省：平台对外地址 ``server.public_url``，没配用本机地址。"""
    try:
        server = composer.server
    except RuntimeError:
        # 只有测试里的组合根没有完整配置：此时没有对外地址可言
        return LOCAL_URL
    return server.public_url or LOCAL_URL


class _Parts:
    """造好的真实现。"""

    def __init__(self, services: NotifyServices, handler: DeliveryHandler,
                 mail: SmtpTransactionalMail) -> None:
        """收拢各部件。"""
        self.services = services
        self.handler = handler
        self.mail = mail


class _NotifierFacade:
    """``Notifier`` 的外壳：转调真通知线。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    @property
    def real(self) -> OwnerNotifier:
        """真通知线（测试与评测摆布用）。"""
        return self._built.get().services.notifier

    async def notify(self, scope: Scope, notification: Notification) -> NotifyOutcome:
        """发一条。"""
        return await self.real.notify(scope, notification)

    async def remaining_today(self, scope: Scope) -> int:
        """今天还剩几个主动名额。"""
        return await self.real.remaining_today(scope)

    async def settings(self, scope: Scope) -> NotifySettings:
        """通知设置。"""
        return await self.real.settings(scope)


class _MailFacade:
    """``TransactionalMail`` 的外壳：转调 SMTP 事务邮件。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    async def send(self, to: str, subject: str, body: str, *,
                   purpose: Literal["verify_email", "reset_password", "invite"]) -> None:
        """发一封事务邮件。"""
        await self._built.get().mail.send(to, subject, body, purpose=purpose)


def compose(composer: Composer) -> None:
    """接上本线：端口外壳、命令、查询、投递处理器与就绪对账。"""
    section = cast("NotifySection", composer.config_section("notify"))
    push = push_subject(composer) is not None
    built = _Built(composer, section, push=push)
    composer.provide(Notifier, _NotifierFacade(built))
    composer.provide(TransactionalMail, _MailFacade(built))

    def services() -> NotifyServices:
        """命令与查询用的服务。"""
        return built.get().services

    for spec in commands(services, push=push):
        composer.register_command(spec)
    for query in queries(services):
        composer.register_query(query)

    async def deliver(envelope: EventEnvelope) -> None:
        """投递定时到点。"""
        await built.get().handler(envelope)

    async def reconcile(_: Composer) -> None:
        """资源都打开之后、工作者启动之前：补排没排上的投递定时器。"""
        await built.get().handler.reconcile()

    composer.on_event(TIMER_FIRED, deliver, DELIVERY_HANDLER)
    composer.on_ready(reconcile)
