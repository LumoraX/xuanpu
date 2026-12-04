"""收到的邀请（N1 稿第 5.5 节）：扫描与 ``InvitationSeen``、按授权回复（验收 #13 a–e）、过期收回
（验收 #14）、5 分钟刷新与有授权时的 30 分钟定时。

闸门用第二版表的 ``TableGate``，长期授权用 ``FakeGrantsApi``（条件 ``no_conflict`` 经 ``FakeAgenda``
判）；日历是本文件的 ``StubCalendar``，组织者经 ``StubLookup`` 按地址认人。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.governance import events as _gov_events  # noqa: F401 —— 登记治理事件
from server.contexts.governance.api import CounterpartyRule, GrantCondition, GrantDraft, GrantScope
from server.contexts.outbound import events as _events  # noqa: F401 —— 登记对外事件
from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.application.invitations import (
    TIMER_TOPIC,
    UNKNOWN_ORGANIZER,
    InvitationAutoReply,
    InvitationScanner,
    InvitationTimer,
)
from server.contexts.outbound.application.ports import OutboundPorts
from server.contexts.outbound.application.views import OutboundReader
from server.contexts.outbound.forms import command_specs, query_specs
from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.config_sections.v2_outbound import OutboundSection
from server.kernel.connectors.outbound import Recipient
from server.kernel.connectors.sources import ExternalEvent
from server.kernel.gate.ports import Origin
from server.kernel.gate.seal import SealKey
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.agenda import FakeAgenda
from tests.fakes.gate import FakeOwnerWords, FakeSilence, FakeUndo, TableGate
from tests.fakes.governance import FakeGrantsApi
from tests.fakes.memory import FakeMemory
from tests.fakes.models import FakeBudget
from tests.fakes.outbound import FakeOutboundDirectory
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer, scope_for
from tests.fakes.sources import FakeSourceDirectory
from tests.server.outbound.rig import FixedOutward

if TYPE_CHECKING:
    from server.contexts.outbound.domain.invitation import ReceivedInvitation
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope

T = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
A = scope_for("own_a")
BUTLER = A.as_actor(Actor("butler", "butler"))
ZHOU = "fake.contact:1"
ADDRESSES = {"zhou@example.com": Recipient(ZHOU, "老周", "zhou@example.com")}
OC = frozenset({"outbound.send_mail", "outbound.send_message", "outbound.send_invite",
                "outbound.respond_invite"})
TITLE = "Q4 预算评审（机密）"


@dataclass
class StubCalendar:
    """假主日历：直接摆 ``ExternalEvent``，按主人不分（测试只有一位主人）。"""

    source_id: str = "google.calendar"
    events: dict[str, ExternalEvent] = field(default_factory=dict)
    reads: int = 0

    def add(self, external_id: str, start: datetime, *, organizer: str | None,
            my_response: Any = "needs_action", title: str = TITLE) -> None:
        """摆一个别人组织的日程。"""
        self.events[external_id] = ExternalEvent(
            self.source_id, external_id, title, start, start + timedelta(hours=1), False,
            ("me@example.com",), False, my_response=my_response, organizer=organizer)

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """与 [start, end) 交叠的。"""
        self.reads += 1
        return sorted((e for e in self.events.values() if e.start < end and e.end > start),
                      key=lambda e: e.start)

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """取一条；没有为 None。"""
        return self.events.get(external_id)


@dataclass
class StubLookup:
    """按地址认人。"""

    async def identify(self, scope: Scope, address: str) -> Recipient | None:
        """表里有就认得。"""
        return ADDRESSES.get(address)


class World:
    """一套接好的：存储、第二版表闸门、授权、命令总线、扫描与自动回复。"""

    def __init__(self) -> None:
        """造齐。"""
        self.clock = FakeClock(T)
        now = lambda: self.clock.now  # noqa: E731
        self.storage = MemoryStorage(clock=now)
        self.profiles = FakeOwnerProfiles(display_name="陈明")
        self.agenda = FakeAgenda(self.storage, profiles=self.profiles, clock=now)
        memory = FakeMemory(self.storage, clock=now)
        self.grants = FakeGrantsApi(self.storage, self.agenda, memory, clock=now,
                                    profiles=self.profiles, oc_actions=OC)
        key = SealKey()
        self.gate = TableGate(FakeBudget(), grants=self.grants, silence=FakeSilence(),
                              table="v2", clock=now, storage=self.storage, seal_key=key)
        self.bus = InMemoryCommandBus(
            self.gate, deferred=DocumentDeferredStore(lambda: self.storage, clock=now),
            owner_words=FakeOwnerWords(), clock=now, seal_key=key, v2=True,
            blobs=lambda: self.storage.blobs)
        self.directory = FakeOutboundDirectory(owner_id="own_a")
        self.issuer = FakeScopeIssuer()
        self.ports = OutboundPorts(
            storage=lambda: self.storage, gate=lambda: self.gate,
            undo=lambda: FakeUndo(self.clock, self.bus), directory=lambda: self.directory,
            outward=FixedOutward, profiles=lambda: self.profiles, issuer=lambda: self.issuer,
            clock=now, settings=OutboundSection())
        self.calendar = StubCalendar()
        self.sources = FakeSourceDirectory()
        self.sources.connect("own_a", "calendar", self.calendar, primary=True)
        self.scanner = InvitationScanner(self.ports, sources=lambda: self.sources,
                                         lookup=StubLookup)
        for spec in command_specs(self.ports):
            self.bus.register(spec)
        for query in query_specs(self.ports, refresh=self.scanner.refresh_if_stale):
            self.bus.register_query(query)
        self.auto = InvitationAutoReply(self.ports, grants=lambda: self.grants,
                                        bus=lambda: self.bus)
        self.scheduler = FakeScheduler(self.clock, self.storage, issuer=self.issuer)
        self.timer = InvitationTimer(self.ports, self.scanner, grants=lambda: self.grants,
                                     scheduler=lambda: self.scheduler,
                                     owners=self.storage.owners)
        self.cursor = 0

    async def fresh(self, type_: str) -> list[EventEnvelope]:
        """某类事件的全部信封。"""
        return await self.storage.read(A, types=[type_], limit=500)

    async def pump_seen(self) -> None:
        """把新的 ``InvitationSeen`` 交给自动回复。"""
        for env in await self.fresh("outbound.InvitationSeen"):
            if env.seq > self.cursor:
                self.cursor = env.seq
                await self.auto.handle(env)

    async def grant(self, *, conditions: tuple[GrantCondition, ...] = (),
                    actions: tuple[str, ...] = ("outbound.respond_invite",)) -> None:
        """「老周约的会，不冲突就接」：管家提出、主人确认。"""
        scope = GrantScope(effect="commitment", actions=actions,
                           counterparty_rules=(CounterpartyRule("contact", ZHOU, "老周"),),
                           conditions=conditions, until=T + timedelta(days=30))
        g = await self.grants.propose(BUTLER, GrantDraft(scope=scope, summary="老周约的会不冲突就接",
                                                         source_message_id="msg_1"))
        await self.grants.confirm(A, g.id)

    async def only(self) -> ReceivedInvitation:
        """唯一一份存下的邀请。"""
        [inv] = await OutboundDocuments(self.storage.documents).invitations(A, state=None,
                                                                            limit=10)
        return inv


NO_CONFLICT = (GrantCondition("no_conflict", {}),)


async def test_scan_stores_and_seen_once_without_address() -> None:
    """扫描：只存别人组织的；第一次在等发 ``InvitationSeen``（执行者连接），再扫不再发；不存地址。"""
    w = World()
    w.calendar.add("ev1", T + timedelta(days=1), organizer="zhou@example.com")
    assert await w.scanner.scan(A) == 1
    assert await w.scanner.scan(A) == 0
    [env] = await w.fresh("outbound.InvitationSeen")
    assert env.actor.kind == "connection"
    assert env.payload["organizer_id"] == ZHOU and env.payload["my_response"] == "needs_action"
    inv = await w.only()
    assert (inv.organizer_id, inv.organizer_name, inv.state) == (ZHOU, "老周", "needs_action")
    assert "zhou@example.com" not in repr(inv) and "zhou@example.com" not in repr(env.payload)


async def test_unknown_organizer_stored_as_none() -> None:
    """认不出的组织者：号为 ``None``，名字是「不认识的人」。"""
    w = World()
    w.calendar.add("ev1", T + timedelta(days=1), organizer="stranger@example.com")
    await w.scanner.scan(A)
    inv = await w.only()
    assert (inv.organizer_id, inv.organizer_name) == (None, UNKNOWN_ORGANIZER)


async def test_13a_grant_no_conflict_replies_with_grant_basis() -> None:
    """验收 #13 (a)：老周的邀请、不撞会：回复 1 条、``InvitationAnswered.basis=grant``。"""
    w = World()
    await w.grant(conditions=NO_CONFLICT)
    w.calendar.add("ev1", T + timedelta(days=1), organizer="zhou@example.com")
    await w.scanner.scan(A)
    await w.pump_seen()
    responder = await w.directory.responder(A, "google.calendar")
    assert [r.response for r in responder.sent] == ["accepted"]
    [answered] = await w.fresh("outbound.InvitationAnswered")
    assert answered.payload["basis"] == "grant"
    assert (await w.only()).state == "answered"


async def test_13b_conflict_waits_summary_without_title() -> None:
    """验收 #13 (b)：老周的邀请、撞会：派 1 条、停在门前 1 件、摘要不含会议标题。"""
    w = World()
    await w.grant(conditions=NO_CONFLICT)
    start = T + timedelta(days=1)
    await w.agenda.create_event(A, "撞的会", start, start + timedelta(hours=1))
    w.calendar.add("ev1", start, organizer="zhou@example.com")
    await w.scanner.scan(A)
    await w.pump_seen()
    assert len(w.gate.requests) == 1
    [record] = w.gate.decisions.values()
    assert record.verdict == "confirm"
    assert TITLE not in record.request.summary and "Q4" not in record.request.summary
    responder = await w.directory.responder(A, "google.calendar")
    assert responder.sent == []
    assert (await w.only()).decision_id in w.gate.decisions


async def _nothing_dispatched(w: World) -> None:
    """什么都没派：闸门 0 个请求、0 件判定，邀请仍在等、没挂判定。"""
    await w.scanner.scan(A)
    await w.pump_seen()
    assert w.gate.requests == [] and w.gate.decisions == {}
    inv = await w.only()
    assert (inv.state, inv.decision_id) == ("needs_action", None)


async def test_13c_stranger_dispatches_nothing() -> None:
    """验收 #13 (c)：陌生人（认得出但授权不认）的邀请：派 0 条、闸门 0 个请求。"""
    w = World()
    await w.grant(conditions=NO_CONFLICT)
    ADDRESSES["nine@example.com"] = Recipient("fake.contact:9", "老九", "nine@example.com")
    try:
        w.calendar.add("ev1", T + timedelta(days=1), organizer="nine@example.com")
        await _nothing_dispatched(w)
    finally:
        del ADDRESSES["nine@example.com"]


async def test_13d_unknown_organizer_dispatches_nothing() -> None:
    """验收 #13 (d)：``organizer_id=None``：同 (c)。"""
    w = World()
    await w.grant(conditions=NO_CONFLICT)
    w.calendar.add("ev1", T + timedelta(days=1), organizer=None)
    await _nothing_dispatched(w)


async def test_13e_no_respond_grant_dispatches_nothing() -> None:
    """验收 #13 (e)：没有含回邀请的授权：同 (c)。"""
    w = World()
    await w.grant(actions=("outbound.send_message",))
    w.calendar.add("ev1", T + timedelta(days=1), organizer="zhou@example.com")
    await _nothing_dispatched(w)


async def test_seen_replay_dispatches_once() -> None:
    """``InvitationSeen`` 投两次：停在门前的只派一次。"""
    w = World()
    await w.grant(conditions=NO_CONFLICT)
    start = T + timedelta(days=1)
    await w.agenda.create_event(A, "撞的会", start, start + timedelta(hours=1))
    w.calendar.add("ev1", start, organizer="zhou@example.com")
    await w.scanner.scan(A)
    [env] = await w.fresh("outbound.InvitationSeen")
    await w.auto.handle(env)
    await w.auto.handle(env)
    assert len(w.gate.requests) == 1


async def test_14_started_invitation_withdrawn_and_expired() -> None:
    """验收 #14：在等回复的邀请其日程开始后的第一次扫描：收回 1 件、邀请 ``expired``。"""
    w = World()
    await w.grant(conditions=NO_CONFLICT)
    start = T + timedelta(hours=2)
    await w.agenda.create_event(A, "撞的会", start, start + timedelta(hours=1))
    w.calendar.add("ev1", start, organizer="zhou@example.com")
    await w.scanner.scan(A)
    await w.pump_seen()
    decision_id = (await w.only()).decision_id
    assert decision_id is not None
    await w.clock.advance(3 * 3600)
    await w.scanner.scan(A)
    assert w.gate.decisions[decision_id].resolution == "withdrawn"
    assert (await w.only()).state == "expired"


async def test_cancelled_invitation_expires_without_decision() -> None:
    """对方取消（日历里没了）：在等的邀请记 ``expired``；没有判定就不收回。"""
    w = World()
    w.calendar.add("ev1", T + timedelta(days=1), organizer="zhou@example.com")
    await w.scanner.scan(A)
    del w.calendar.events["ev1"]
    await w.scanner.scan(A)
    assert (await w.only()).state == "expired"


async def test_list_refreshes_after_five_minutes() -> None:
    """看邀请列表：第一次读一次日历；5 分钟内不再读；过了再读。"""
    w = World()
    w.calendar.add("ev1", T + timedelta(days=1), organizer="zhou@example.com")
    data = await w.bus.query(A, "outbound.invitations", {})
    assert w.calendar.reads == 1 and len(data["invitations"]) == 1
    view = data["invitations"][0]
    assert view["organizer"] == {"contact_id": ZHOU, "name": "老周"}
    await w.bus.query(A, "outbound.invitations", {})
    assert w.calendar.reads == 1
    await w.clock.advance(301)
    await w.bus.query(A, "outbound.invitations", {})
    assert w.calendar.reads == 2


async def test_timer_only_with_grant() -> None:
    """没有回邀请的授权不排定时；有了排在 30 分钟后；到点读一次再排下一次；授权收回就停。"""
    w = World()
    await w.timer.ensure(A)
    assert await w.scheduler.pending(A, topic=TIMER_TOPIC) == []
    await w.grant()
    await w.timer.ensure(A)
    [timer] = await w.scheduler.pending(A, topic=TIMER_TOPIC)
    assert timer.at == T + timedelta(minutes=30)
    await w.timer.ensure(A)
    assert len(await w.scheduler.pending(A, topic=TIMER_TOPIC)) == 1
    fired = _fired(w)
    await w.scheduler.cancel(A, key=TIMER_TOPIC)
    await w.timer.on_timer(fired)
    assert w.calendar.reads == 1
    assert len(await w.scheduler.pending(A, topic=TIMER_TOPIC)) == 1
    for g in await w.grants.active(A):
        await w.grants.revoke(A, g.id)
    await w.scheduler.cancel(A, key=TIMER_TOPIC)
    await w.timer.on_timer(fired)
    assert w.calendar.reads == 1
    assert await w.scheduler.pending(A, topic=TIMER_TOPIC) == []


def _fired(w: World) -> Any:
    """一条到点事件（只用到主人与载荷）。"""
    @dataclass
    class Fired:
        """假信封。"""

        owner_id: str
        payload: dict[str, Any]

    return Fired("own_a", {"key": TIMER_TOPIC, "topic": TIMER_TOPIC, "payload": {},
                           "late_by_seconds": 0.0})


async def test_answered_elsewhere_closes() -> None:
    """来源说主人已在别处回过：邀请记 ``closed``，不再发 ``InvitationSeen``。"""
    w = World()
    w.calendar.add("ev1", T + timedelta(days=1), organizer="zhou@example.com")
    await w.scanner.scan(A)
    w.calendar.events["ev1"] = replace(w.calendar.events["ev1"], my_response="accepted")
    await w.scanner.scan(A)
    assert (await w.only()).state == "closed"
    assert len(await w.fresh("outbound.InvitationSeen")) == 1


async def test_14_butler_reply_waiting_withdrawn_after_start() -> None:
    """验收 #14 管家路径：管家派的回邀请停在门前，经 ``note_reply_pending`` 记下判定号；
    日程开始后的第一次扫描收回这 1 件、邀请 ``expired``。"""
    w = World()
    start = T + timedelta(hours=2)
    w.calendar.add("ev1", start, organizer="zhou@example.com")
    await w.scanner.scan(A)
    inv = await w.only()
    result = await w.bus.dispatch(
        BUTLER, "outbound.respond_invite",
        {"invitation_id": inv.id, "response": "accepted", "said_as": "老周"},
        labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED, on_silence="skip")
    assert result.waiting and result.decision_id is not None
    api = OutboundReader(w.ports)
    assert await api.note_reply_pending(scope_for("own_b"), inv.id, result.decision_id) is False
    assert await api.note_reply_pending(BUTLER, inv.id, result.decision_id) is True
    assert (await w.only()).decision_id == result.decision_id
    await w.clock.advance(3 * 3600)
    await w.scanner.scan(A)
    assert w.gate.decisions[result.decision_id].resolution == "withdrawn"
    expired = await w.only()
    assert expired.state == "expired"
    assert await api.note_reply_pending(BUTLER, inv.id, "dec_other") is False
