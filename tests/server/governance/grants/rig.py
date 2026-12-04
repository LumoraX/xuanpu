"""长期授权测试的共用装配：内存存储、可拨的假时钟、假定时器、真 ``GrantsService``。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.api import (
    CounterpartyRule,
    GrantCondition,
    GrantDraft,
    GrantSchedule,
    GrantScope,
)
from server.contexts.governance.grants.application.factory import build_service
from server.contexts.governance.grants.application.timers import GrantTimerHandler, GrantTimers
from server.contexts.governance.grants.domain.model import GrantLimits
from server.kernel.commands import CommandContext, CommandResult, CommandSpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import Counterparty, EffectClass, GateFacts, GateRequest, Origin
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.agenda import FakeAgenda
from tests.fakes.memory import FakeMemory
from tests.fakes.notify import RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from server.contexts.governance.grants.application.service import GrantsService
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Label, Scope

A = scope_for("own_a")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
T0 = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
"""上海 2026-12-01（周二）10:00。"""
RESPOND = "outbound.respond_invite"
MAIL = "outbound.send_mail"
MESSAGE = "outbound.send_message"
INVITE = "outbound.send_invite"
CATALOG = {RESPOND: frozenset({"commitment"}), MAIL: frozenset({"outward"}),
           MESSAGE: frozenset({"outward"}), INVITE: frozenset({"outward"})}
"""真效应的 OC 目录（N1 的四条命令）。"""
ZHOU = "fake.contact:1"
LI = "fake.contact:2"
HOURS = GrantCondition("working_hours", {"start": "09:00", "end": "18:00", "weekdays": "1-5"})
FREE = GrantCondition("no_conflict", {})


def at(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    """2026-12 的某个 UTC 时刻。"""
    return datetime(2026, 12, day, hour, minute, second, tzinfo=UTC)


def draft(*, effect: str = "commitment", actions: tuple[str, ...] = (RESPOND,),
          people: tuple[tuple[str, str], ...] = ((ZHOU, "老周"),),
          conditions: tuple[GrantCondition, ...] = (), until: datetime | None = None,
          schedule: GrantSchedule | None = None, summary: str = "随便写的复述") -> GrantDraft:
    """造一份草稿：对 ``people`` 里每位一条 ``contact`` 规则，缺省到 ``T0 + 30 天``。"""
    rules = tuple(CounterpartyRule("contact", ref, label) for ref, label in people)
    scope = GrantScope(effect=cast("Any", effect), actions=actions, counterparty_rules=rules,
                       conditions=conditions, until=until or T0 + timedelta(days=30),
                       schedule=schedule)
    return GrantDraft(scope=scope, summary=summary, source_message_id="msg_1")


def request(*, cp: tuple[str, ...] = (ZHOU,), window: tuple[datetime, datetime] | None = None,
            effect: EffectClass = EffectClass.COMMITMENT, action: str = RESPOND,
            labels: tuple[Label, ...] = (OWNER_LABEL,),
            origin: Origin = Origin.BUTLER_DRAFTED, scope: Scope = BUTLER) -> GateRequest:
    """一次管家的闸门请求。"""
    facts = GateFacts(counterparty=tuple(Counterparty(c, c) for c in cp), window=window,
                      reply="accepted")
    return GateRequest(scope=scope, effect=effect, action=action, target=cp[0] if cp else None,
                       input_labels=labels, origin=origin, summary="回邀请", change="none",
                       facts=facts)


@dataclass
class GrantsRig:
    """一套接好的长期授权：服务、存储、时钟、定时、通知、处理器。"""

    clock: FakeClock
    storage: MemoryStorage
    profiles: FakeOwnerProfiles
    agenda: FakeAgenda
    memory: FakeMemory
    scheduler: FakeScheduler
    notifier: RecordingNotifier
    service: GrantsService
    handler: GrantTimerHandler
    seen: int = field(default=0)

    @property
    def now(self) -> datetime:
        """现在。"""
        return self.clock.now

    async def advance_to(self, when: datetime) -> list[EventEnvelope]:
        """拨到 ``when``，触发到点的定时，把新的 ``TimerFired`` 交给处理器；交回新事件。"""
        await self.clock.advance((when - self.clock.now).total_seconds())
        fired = [e for e in await self.events() if e.type == "workflow.TimerFired"]
        for envelope in fired[self.seen:]:
            await self.handler(envelope)
        self.seen = len(fired)
        return await self.events()

    async def events(self, type_: str | None = None) -> list[EventEnvelope]:
        """这位主人的事件（可按类型筛）。"""
        found = await self.storage.read(A)
        return [e for e in found if type_ is None or e.type == type_]


def make_rig(limits: GrantLimits | None = None) -> GrantsRig:
    """造一套。"""
    clock = FakeClock(T0)
    now = lambda: clock.now  # noqa: E731
    storage = MemoryStorage(clock=now)
    issuer = FakeScopeIssuer()
    profiles = FakeOwnerProfiles(timezone="Asia/Shanghai")
    agenda = FakeAgenda(storage, profiles=profiles, clock=now)
    memory = FakeMemory(storage, clock=now)
    scheduler = FakeScheduler(clock, storage, issuer=issuer)
    notifier = RecordingNotifier(clock=clock, profiles=profiles)
    lim = limits or GrantLimits()
    service = build_service(storage=lambda: storage, agenda=lambda: agenda,
                            memory=lambda: memory, profiles=lambda: profiles,
                            scheduler=lambda: scheduler, catalog=lambda: CATALOG, clock=now,
                            limits=lim)
    handler = GrantTimerHandler(storage=lambda: storage, issuer=lambda: issuer,
                                timers=GrantTimers(lambda: scheduler, lim),
                                notifier=lambda: notifier, profiles=lambda: profiles, clock=now)
    return GrantsRig(clock, storage, profiles, agenda, memory, scheduler, notifier, service,
                     handler)


class _SendInput(BaseModel):
    """假对外命令的入参：对方（contact_id）与可选的时间窗。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(json_schema_extra={"label": {"zh": "对方", "en": "To"}})
    start: datetime | None = Field(None, json_schema_extra={"label": {"zh": "起", "en": "Start"}})
    end: datetime | None = Field(None, json_schema_extra={"label": {"zh": "止", "en": "End"}})


def fake_oc_specs(sent: list[CommandContext] | None = None) -> list[CommandSpec]:
    """N1 四条命令的同名假命令（设计稿第 3 节：测试里登记同名的假命令），带 ``facts`` 钩子。"""
    log = sent if sent is not None else []

    async def handler(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """记下上下文，办成。"""
        log.append(ctx)
        return CommandResult(ok=True, data={"sent": True})

    async def facts(scope: Scope, model: BaseModel) -> GateFacts:
        """对方是 ``to``；有起止就是时间窗。"""
        args = _SendInput.model_validate(model.model_dump())
        window = (args.start, args.end) if args.start and args.end else None
        return GateFacts(counterparty=(Counterparty(args.to, args.to),), window=window,
                         reply="accepted", channel="invite")

    def one(name: str, effect: EffectClass) -> CommandSpec:
        """一条假命令。"""
        return CommandSpec(name=name, input_model=_SendInput, handler=handler,
                           form=form_from_model(_SendInput, section="connections"),
                           effect=effect, title={"zh": name, "en": name}, change="create",
                           target_field="to", facts=facts)

    return [one(RESPOND, EffectClass.COMMITMENT), one(MAIL, EffectClass.OUTWARD),
            one(MESSAGE, EffectClass.OUTWARD), one(INVITE, EffectClass.OUTWARD)]
