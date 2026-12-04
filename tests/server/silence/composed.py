"""组合根里的久不回（集成用例与 HTTP 共用）：真闸门、真门后执行、本线组合模块、N1 两条命令的同名假命令。

补齐模块会连命令总线与闸门一起补（建在假实现上），这里补齐时跳过命令总线、闸门与久不回规划，让组合根
收尾时自己造第二版总线、建在真闸门上——R12 问的才是本线的 ``SilencePlanner``。

假命令 ``outbound.send_mail``、``outbound.send_invite``（N1 合入之前）：入参带拟稿号，处理函数发的是
``drafts`` 里那份稿的**最新**正文（主人在等时改了，到点发改过的），记进 ``outbox``；``facts`` 钩子交出
对方、正文、期限与拟稿号。署名（``signed_as``）归 N1，这里只断言依据 ``basis``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime  # noqa: TC003 —— pydantic 运行时要解析注解
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ConfigDict, Field

from server.composition import Composer, gate, import_event_modules, silence
from server.contexts.steward.extensions import ScheduledTurns
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus, CommandContext, CommandResult, CommandSpec
from server.kernel.events.ports import EventHandlerRegistry
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    Gate,
    GateFacts,
    Origin,
    SilencePlanner,
)
from server.kernel.notify.ports import Notifier
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from tests.fakes.composition import fake_ports
from tests.fakes.scope import scope_for
from tests.server.silence.fixtures import NOW
from tests.server.test_v2_wiring import config

if TYPE_CHECKING:
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.memory import InMemoryEventBus
    from server.kernel.notify.ports import Notification
    from server.kernel.scope import Label, Scope
    from tests.fakes.notify import RecordingNotifier
    from tests.fakes.scheduler import FakeClock

OWNER = scope_for("own_a")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
MAIL = "outbound.send_mail"
INVITE = "outbound.send_invite"


class SendInput(BaseModel):
    """假发送命令的入参：对方、拟稿号、期限。"""

    model_config = ConfigDict(extra="forbid")

    to: str = Field(json_schema_extra={"label": {"zh": "对方", "en": "To"}})
    draft_id: str = Field(json_schema_extra={"label": {"zh": "拟稿", "en": "Draft"}})
    deadline: datetime | None = Field(None, json_schema_extra={"label": {"zh": "期限",
                                                                          "en": "Deadline"}})


@dataclass
class Sent:
    """假发件箱里的一封。"""

    to: str
    body: str
    basis: str | None
    deferred: bool


@dataclass
class World:
    """组合好的一套与它的假发件箱、拟稿。"""

    composer: Composer
    clock: FakeClock
    drafts: dict[str, str] = field(default_factory=dict)
    outbox: list[Sent] = field(default_factory=list)

    @property
    def bus(self) -> CommandBus:
        """命令总线。"""
        return cast("CommandBus", self.composer.port(CommandBus))

    @property
    def notifier(self) -> RecordingNotifier:
        """记通知的假通知线。"""
        return cast("RecordingNotifier", self.composer.port(Notifier))

    async def idle(self) -> None:
        """等事件都分发完。"""
        events = cast("InMemoryEventBus", self.composer.port(EventHandlerRegistry))
        await events.idle()

    async def advance_to(self, when: datetime) -> None:
        """拨钟到 ``when``（触发到点的定时）并等分发完。"""
        await self.clock.advance((when - self.clock.now).total_seconds())
        await self.idle()

    async def send(self, body: str = "老周，方案正在收尾，周五前发您", *, to: str = "老周",
                   draft_id: str = "drf_1", on_silence: str | None = "do",
                   command: str = MAIL, deadline: datetime | None = None,
                   labels: tuple[Label, ...] = (OWNER_LABEL,)) -> CommandResult:
        """管家发一份拟稿（管家拟的、不带主人原话）。"""
        self.drafts[draft_id] = body
        payload: dict[str, Any] = {"to": to, "draft_id": draft_id}
        if deadline is not None:
            payload["deadline"] = deadline.isoformat()
        result = await self.bus.dispatch(BUTLER, command, payload, labels=labels,
                                         origin=Origin.BUTLER_DRAFTED,
                                         on_silence=cast("Any", on_silence))
        await self.idle()
        return result

    async def append(self, type_: str, payload: dict[str, Any]) -> None:
        """以主人的作用域追加一条事件（模拟 N1 发的改稿、丢稿事件）。"""
        storage = cast("Storage", self.composer.port(Storage))
        async with storage.unit_of_work(OWNER) as uow:
            uow.events.append(type_, payload, label=OWNER_LABEL)
        await self.idle()

    async def events(self, type_: str) -> list[EventEnvelope]:
        """主人 A 某种事件。"""
        storage = cast("Storage", self.composer.port(Storage))
        return [e for e in await storage.read(OWNER) if e.type == type_]

    def sent(self, kind: str) -> list[Notification]:
        """发给主人 A 的某种通知。"""
        return [n for owner, n, _ in self.notifier.sent if owner == "own_a" and n.kind == kind]


def fake_send_specs(world: World) -> list[CommandSpec]:
    """N1 两条命令的同名假命令（带 ``facts`` 钩子）。"""

    async def handler(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """发拟稿的最新一版。"""
        args = SendInput.model_validate(model.model_dump())
        world.outbox.append(Sent(args.to, world.drafts[args.draft_id], ctx.basis, ctx.deferred))
        return CommandResult(ok=True, data={"sent": True})

    async def facts(scope: Scope, model: BaseModel) -> GateFacts:
        """对方、正文（最新稿）、期限、拟稿号。"""
        args = SendInput.model_validate(model.model_dump())
        return GateFacts(counterparty=(Counterparty(f"probe:{args.to}", args.to),),
                         content=(world.drafts[args.draft_id],), deadline=args.deadline,
                         draft_ref=args.draft_id, channel="mail")

    def one(name: str) -> CommandSpec:
        """一条假命令。"""
        return CommandSpec(name=name, input_model=SendInput, handler=handler,
                           form=form_from_model(SendInput, section="connections"),
                           effect=EffectClass.OUTWARD, title={"zh": "发出去", "en": "Send"},
                           change="create", target_field="to", facts=facts)

    return [one(MAIL), one(INVITE)]


class _NoTurns:
    """用不到到点的一轮。"""

    async def run(self, scope: Any, **kw: Any) -> None:
        """不该被调。"""
        raise AssertionError("不该触发到点的一轮")


async def composed(*, silence_on: bool = True, start: datetime = NOW) -> World:
    """钉住时钟的组合根（时钟拨到 ``start``）；``silence_on`` 为假时久不回段关着。"""
    ports = fake_ports(v2=True)
    clock = cast("Any", ports[Scheduler]).clock
    cfg = config(v2=True, silence=silence_on)
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2,
                        overrides={WallClock: lambda: clock.now, ScheduledTurns: _NoTurns()})
    world = World(composer, clock)
    import_event_modules()
    gate.compose(composer)
    silence.compose(composer)
    for spec in fake_send_specs(world):
        composer.register_command(spec)
    taken = set(composer.ports()) | composer.promised_ports()
    skip = {CommandBus, Gate, SilencePlanner}
    for port_type, impl in ports.items():
        if port_type not in taken and port_type not in skip:
            composer.provide(port_type, impl)
    composer.finish()
    await clock.advance((start - clock.now).total_seconds())
    return world
