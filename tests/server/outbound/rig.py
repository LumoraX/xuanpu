"""对外上下文的测试台：真闸门（第二版表）、第二版命令总线、暂存与门后执行、假渠道。

闸门用 ``GovernedGate``（内存存储），这样 ``DecisionRequested``、``DecisionMade``、``DecisionWithdrawn``、
``EffectRecorded`` 都是真事件；``pump`` 把新事件依次交给本上下文的订阅与门后执行的两个分支（与生产
的处理器同一套代码），``replay`` 把一条事件再投一次（测至少一次投递）。时钟、主人原话核对、久不回规划、
对外名义都可控。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.governance import events as _gov_events  # noqa: F401 —— 登记治理事件类型
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.outbound import events as _events  # noqa: F401 —— 登记对外事件类型
from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.application.decisions import DraftDecisions
from server.contexts.outbound.application.ports import OutboundPorts
from server.contexts.outbound.domain.invitation import observe
from server.contexts.outbound.forms import command_specs, query_specs
from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DeferredRunner, DocumentDeferredStore
from server.kernel.config_sections.v2_outbound import OutboundSection
from server.kernel.gate.ports import Origin, SilencePlan
from server.kernel.gate.seal import SealKey
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import FakeOwnerWords, FakeSilence, FakeUndo
from tests.fakes.models import FakeBudget
from tests.fakes.outbound import FakeContact, FakeOutboundDirectory
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.outbound.domain.invitation import ReceivedInvitation
    from server.contexts.outbound.domain.signature import OutwardMode
    from server.kernel.commands import CommandResult
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.gate.ports import GateFacts
    from server.kernel.scope import Label, Scope

T = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
OWNER = scope_for("own_a")
BUTLER = OWNER.as_actor(Actor("butler", "butler"))
OTHER = scope_for("own_b")
PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=None)
CONTACTS = (
    FakeContact("张伟", aliases=("老张",), address="zhang.wei@example.com"),   # fake.contact:1
    FakeContact("周明", aliases=("老周",), address="ou_zhouming"),             # fake.contact:2
    FakeContact("李强", aliases=("李总",), address="li.qiang@example.com"),    # fake.contact:3
)
ZHANG, ZHOU, LI = "fake.contact:1", "fake.contact:2", "fake.contact:3"
ADDRESSES = ("zhang.wei@example.com", "ou_zhouming", "li.qiang@example.com")


@dataclass
class FixedOutward:
    """可改的对外名义。"""

    mode: OutwardMode = "owner_confirmed_as_owner;grant_as_butler"

    async def outward_mode(self, scope: Scope) -> OutwardMode:
        """当前设置。"""
        return self.mode


@dataclass
class Rig:
    """一套接好的对外上下文；见模块说明。"""

    vouch: bool | Callable[[Scope, str, GateFacts], bool] = True
    silence_plan: SilencePlan | None = PLAN
    connected: frozenset[Any] = frozenset({"mail", "message", "invite"})
    clock: FakeClock = field(default_factory=lambda: FakeClock(T))
    cursor: int = 0

    def __post_init__(self) -> None:
        """造齐：存储、真闸门、总线、暂存、门后执行、假渠道，登记本上下文的命令与查询。"""
        now = lambda: self.clock.now  # noqa: E731
        self.storage = MemoryStorage(clock=now)
        key = SealKey()
        self.silence = FakeSilence(self.silence_plan)
        self.gate = GovernedGate(storage=lambda: self.storage, budget=FakeBudget, clock=now,
                                 table="v2", silence=lambda: self.silence, seal_key=key)
        self.store = DocumentDeferredStore(lambda: self.storage, clock=now)
        self.words = FakeOwnerWords(self.vouch)
        self.bus = InMemoryCommandBus(self.gate, deferred=self.store, owner_words=self.words,
                                      clock=now, seal_key=key, v2=True,
                                      blobs=lambda: self.storage.blobs)
        self.undo = FakeUndo(self.clock, self.bus)
        self.directory = FakeOutboundDirectory(CONTACTS, owner_id="own_a",
                                               connected=self.connected)
        self.profiles = FakeOwnerProfiles(display_name="陈明")
        self.outward = FixedOutward()
        issuer = FakeScopeIssuer()
        self.ports = OutboundPorts(
            storage=lambda: self.storage, gate=lambda: self.gate, undo=lambda: self.undo,
            directory=lambda: self.directory, outward=lambda: self.outward,
            profiles=lambda: self.profiles, issuer=lambda: issuer, clock=now,
            settings=OutboundSection())
        for spec in command_specs(self.ports):
            self.bus.register(spec)
        for query in query_specs(self.ports):
            self.bus.register_query(query)
        self.decisions = DraftDecisions(self.ports)
        self.runner = DeferredRunner(
            store=self.store, bus=lambda: self.bus, gate=lambda: self.gate,
            storage=lambda: self.storage, issuer=lambda: issuer,
            scheduler=lambda: _no_scheduler(), clock=now)

    # ---- 事件 ----

    async def deliver(self, envelope: EventEnvelope) -> None:
        """把一条事件交给本上下文的订阅与门后执行的两个分支。"""
        await self.decisions.handle(envelope)
        await self.runner.run_branch(envelope)
        await self.runner.void_branch(envelope)

    async def pump(self) -> None:
        """把新提交的事件依次投递，直到没有新的（投递时又产生的也投）。"""
        while True:
            fresh = await self.storage.read(OWNER, after_seq=self.cursor)
            if not fresh:
                return
            for envelope in fresh:
                self.cursor = envelope.seq
                await self.deliver(envelope)

    async def envelopes(self, type: str) -> list[EventEnvelope]:
        """这位主人某类事件的全部信封。"""
        return await self.storage.read(OWNER, types=[type], limit=500)

    async def events(self, type: str) -> list[dict[str, Any]]:
        """这位主人某类事件的载荷。"""
        return [e.payload for e in await self.envelopes(type)]

    async def outcomes(self, decision_id: str | None = None) -> list[str]:
        """对外动作留痕的结果（``EffectRecorded.outcome``），按先后；给了判定号只看那一件。

        不给判定号时只看发送、回邀请、撤回邀请这几类的判定（建稿、改稿的 ``done`` 不算）。
        """
        outward = {p["decision_id"] for p in await self.events("governance.GateDecided")
                   if p["effect"] in ("outward", "commitment")}
        return [p["outcome"] for p in await self.events("governance.EffectRecorded")
                if (p["decision_id"] == decision_id if decision_id else
                    p["decision_id"] in outward)]

    # ---- 动作 ----

    async def draft(self, body: str = "老张，我晚十分钟到。", *, channel: str = "message",
                    to: tuple[tuple[str, str], ...] = ((ZHANG, "老张"),),
                    labels: tuple[Label, ...] = (OWNER_LABEL,), **extra: Any) -> str:
        """管家建一份稿，交回拟稿号。"""
        payload = {"channel": channel, "body": body,
                   "to": [{"contact_id": c, "said_as": s} for c, s in to], **extra}
        result = await self.bus.dispatch(BUTLER, "outbound.create_draft", payload,
                                         labels=list(labels), origin=Origin.OWNER_SAID)
        assert result.ok, result.reason
        return str(result.data["draft_id"])

    async def butler_send(self, draft_id: str, *, channel: str = "message",
                          labels: tuple[Label, ...] = (OWNER_LABEL,),
                          origin: Origin = Origin.OWNER_SAID, on_silence: str | None = "do",
                          key: str | None = None, version: int | None = None,
                          pump: bool = True) -> CommandResult:
        """管家发一份稿（带主人那条消息作证据与拟稿版本，缺省取当前版本），然后投递产生的事件。"""
        if version is None:
            version = (await self.stored_draft(draft_id)).version
        result = await self.bus.dispatch(
            BUTLER, f"outbound.send_{channel}", {"draft_id": draft_id, "draft_version": version},
            labels=list(labels), origin=origin, evidence_ref="msg_1",
            on_silence=on_silence,  # type: ignore[arg-type]
            idempotency_key=key)
        if pump:
            await self.pump()
        return result

    async def approve(self, decision_id: str, approved: bool = True) -> None:
        """主人在「等我」里拍板，然后投递。"""
        await self.gate.resolve(OWNER, decision_id, approved=approved)
        await self.pump()

    async def stored_draft(self, draft_id: str) -> Any:
        """读拟稿。"""
        stored = await OutboundDocuments(self.storage.documents).draft(OWNER, draft_id)
        assert stored is not None
        return stored.value

    async def invitation(self, *, start: datetime | None = None,
                         organizer_id: str | None = ZHOU,
                         title: str = "Q4 预算评审") -> ReceivedInvitation:
        """存一份等我回复的邀请（扫描是 Task 6 的事，这里直接写）。"""
        begin = start or T + timedelta(days=1)
        inv, _ = observe(None, source_id="google", external_id="ev1", title=title,
                         start=begin, end=begin + timedelta(hours=1), organizer_id=organizer_id,
                         organizer_name="周明", my_response="needs_action",
                         label=EXTERNAL_LABEL, now=self.clock.now)
        async with self.storage.unit_of_work(OWNER) as uow:
            await OutboundDocuments(uow.documents).put_invitation(OWNER, inv, expected=None)
        return inv


def _no_scheduler() -> Any:
    """测试台不排清扫定时：门后执行只用到执行与作废两个分支。"""
    raise AssertionError("测试台里不该用到调度器")


__all__ = ["ADDRESSES", "BUTLER", "LI", "OTHER", "OWNER", "PLAN", "T", "ZHANG", "ZHOU", "Rig"]
