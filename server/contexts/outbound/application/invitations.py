"""收到的邀请（N1 稿第 5.5 节）：扫描、``InvitationSeen``、按授权回复、过期收回、定时。

- **扫描**（``InvitationScanner.scan``）：经 ``SourceDirectory.primary(scope, "calendar")`` 取主日历（来源
  已由连接侧包了闸，读也留痕），列出今后 ``invitation_horizon_days`` 天里 ``organizer_is_owner=False``
  的日程，按（来源，外部 id）存成 ``outbound.invitation``。组织者的原始地址只交给目录认人
  （``OrganizerLookup.identify``），只存认出来的 ``contact_id`` 与名字，认不出为 ``None``。``my_response``
  第一次变成 ``needs_action`` 时发 ``InvitationSeen``（执行者是连接，不上舞台）。
- **过期收回**：在等的邀请（``needs_action``）日程已开始、已取消或已从日历消失，记 ``expired``；它若
  有在等主人定的回复（``decision_id``），以管家身份 ``Gate.withdraw(reason="邀请已过期或被取消")``。
- **什么时候读**：看邀请列表时距上次超过 ``invitation_refresh_minutes`` 分钟（``refresh_if_stale``）；
  主人有覆盖 ``outbound.respond_invite`` 的有效授权时，另有每 ``invitation_scan_minutes`` 分钟一次的
  定时 ``outbound.invitation_scan``（``InvitationTimer``）。没有授权就不定时读，免得留痕里全是读日历。
- **按授权回复**（``InvitationAutoReply``，订阅 ``outbound.InvitationSeen``）：先按授权的对象规则过滤——
  ``organizer_id`` 为空、或 ``GrantsApi.covers`` 为假，什么都不派（不进「等我」、不发通知）；为真才以
  ``ScopeIssuer.system(owner, actor_id="outbound.invitations")`` 派 ``respond_invite(accepted)``，来源
  ``butler_drafted``、不带证据、不带邀请的外来标签（邀请是起因不是数据；总线把空标签当外来，
  所以如实传主人的：用到的只有主人确认过的授权）。停在门前时把判定号记在邀请上，过期时
  据此收回。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast

from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.application.commands import append, reader
from server.contexts.outbound.domain.invitation import (
    invitation_id,
    is_expired,
    mark_expired,
    observe,
)
from server.contexts.outbound.events import InvitationSeen
from server.kernel.gate.ports import DecisionNotWaiting, Origin
from server.kernel.scope import OWNER_LABEL, Actor, OwnerId, OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.governance.api import GrantsApi
    from server.contexts.outbound.application.ports import OrganizerLookup, OutboundPorts
    from server.contexts.outbound.domain.invitation import ReceivedInvitation
    from server.kernel.commands import CommandBus
    from server.kernel.connectors.sources import CalendarSource, ExternalEvent, SourceDirectory
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope
    from server.kernel.workflow.ports import Scheduler

logger = logging.getLogger(__name__)

RESPOND = "outbound.respond_invite"
"""回邀请的命令名。"""

ACTOR_ID = "outbound.invitations"
"""派回邀请、定时扫描时系统作用域的执行者 id。"""

SEEN_HANDLER = "outbound.invitations"
"""``InvitationSeen`` 处理器名。"""

TIMER_HANDLER = "outbound.invitation_scan"
"""定时到点的处理器名。"""

PLAN_HANDLER = "outbound.invitation_scan_plan"
"""授权确认、延期时补排定时的处理器名。"""

TIMER_TOPIC = "outbound.invitation_scan"
"""定时的主题与键。"""

GRANT_EVENTS = ("governance.GrantConfirmed", "governance.GrantExtended")
"""授权生效或延期：可能要开始定时读。"""

WITHDRAW_REASON = "邀请已过期或被取消"
"""过期收回的理由。"""

UNKNOWN_ORGANIZER = "不认识的人"
"""认不出组织者时给人看的名字（不放原始地址）。"""

WAITING_LIMIT = 500
"""过期检查一次最多看多少份在等的邀请。"""

BUTLER = Actor("butler", "butler")


class InvitationScanner:
    """读主日历、存邀请、发 ``InvitationSeen``、收回过期的。"""

    def __init__(self, ports: OutboundPorts, *, sources: Callable[[], SourceDirectory],
                 lookup: Callable[[], OrganizerLookup | None]) -> None:
        """注入端口包、来源目录与认组织者的目录（没有交回 ``None``，组织者一律认不出）。"""
        self._ports = ports
        self._sources = sources
        self._lookup = lookup
        self._last: dict[str, datetime] = {}

    async def refresh_if_stale(self, scope: Scope) -> None:
        """距上次读超过 ``invitation_refresh_minutes`` 分钟就读一次（看邀请列表时调）。"""
        last = self._last.get(scope.owner_id)
        stale = timedelta(minutes=self._ports.settings.invitation_refresh_minutes)
        if last is None or self._ports.clock() - last > stale:
            await self.scan(scope)

    async def scan(self, scope: Scope) -> int:
        """读一次主日历；交回这次第一次在等的邀请数。没连日历什么都不做。"""
        now = self._ports.clock()
        self._last[scope.owner_id] = now
        primary = await self._sources().primary(scope, "calendar")
        if primary is None:
            return 0
        calendar = cast("CalendarSource", self._sources().get(primary))
        horizon = now + timedelta(days=self._ports.settings.invitation_horizon_days)
        events = [e for e in await calendar.list_events(scope, start=now, end=horizon)
                  if not e.organizer_is_owner]
        fresh = 0
        for event in events:
            fresh += await self._observe(scope, event)
        await self._expire(scope, calendar, {e.external_id for e in events})
        return fresh

    async def _organizer(self, scope: Scope, event: ExternalEvent) -> tuple[str | None, str]:
        """组织者认成（联系人号，名字）；认不出（含没给地址）为（``None``，不认识的人）。"""
        lookup = self._lookup()
        if event.organizer is None or lookup is None:
            return None, UNKNOWN_ORGANIZER
        found = await lookup.identify(scope, event.organizer)
        return (None, UNKNOWN_ORGANIZER) if found is None else (found.contact_id, found.name)

    async def _observe(self, scope: Scope, event: ExternalEvent) -> int:
        """存一份看到的邀请；第一次在等时发 ``InvitationSeen``（执行者是连接）。交回 0 或 1。"""
        organizer_id, organizer_name = await self._organizer(scope, event)
        writer = scope.as_actor(Actor("connection", event.source_id))
        async with self._ports.storage().unit_of_work(writer) as uow:
            docs = OutboundDocuments(uow.documents)
            stored = await docs.invitation(writer, _id_of(event))
            existing = None if stored is None else stored.value
            record, first = observe(
                existing, source_id=event.source_id, external_id=event.external_id,
                title=event.title, start=event.start, end=event.end,
                organizer_id=organizer_id, organizer_name=organizer_name,
                my_response=event.my_response, label=event.label, now=self._ports.clock())
            if existing is not None and replace(record, updated_at=existing.updated_at) \
                    == existing:
                return 0
            await docs.put_invitation(writer, record,
                                      expected=None if stored is None else stored.version)
            if first:
                append(uow, "outbound.InvitationSeen", InvitationSeen(
                    invitation_id=record.id, source_id=record.source_id, start=record.start,
                    end=record.end, organizer_id=record.organizer_id,
                    my_response=record.my_response), record.label)
        return 1 if first else 0

    async def _expire(self, scope: Scope, calendar: CalendarSource, listed: set[str]) -> None:
        """在等的邀请：已开始、已取消或消失的记 ``expired``，在等主人定的回复收回。"""
        now = self._ports.clock()
        waiting = await reader(self._ports).invitations(scope, state="needs_action",
                                                        limit=WAITING_LIMIT)
        for inv in waiting:
            if inv.source_id != calendar.source_id:
                continue
            gone = inv.external_id not in listed and inv.start > now \
                and await calendar.get_event(scope, inv.external_id) is None
            if is_expired(inv, now=now, gone=gone):
                await self._mark_expired(scope, inv)

    async def _mark_expired(self, scope: Scope, inv: ReceivedInvitation) -> None:
        """记过期；有在等的回复就以管家身份收回（已有结论的只记日志）。"""
        if inv.decision_id is not None:
            try:
                await self._ports.gate().withdraw(scope.as_actor(BUTLER), inv.decision_id,
                                                  reason=WITHDRAW_REASON)
            except DecisionNotWaiting:
                logger.info("邀请 %s 的判定 %s 已不在等，只记过期", inv.id, inv.decision_id)
        async with self._ports.storage().unit_of_work(scope) as uow:
            docs = OutboundDocuments(uow.documents)
            stored = await docs.invitation(scope, inv.id)
            if stored is None or stored.value.state != "needs_action":
                return
            await docs.put_invitation(scope, mark_expired(stored.value, now=self._ports.clock()),
                                      expected=stored.version)


def _id_of(event: ExternalEvent) -> str:
    """日程对应的邀请号。"""
    return invitation_id(event.source_id, event.external_id)


class InvitationAutoReply:
    """``InvitationSeen`` 的处理器：授权认这位组织者时才以系统身份派回邀请（接受）。"""

    def __init__(self, ports: OutboundPorts, *, grants: Callable[[], GrantsApi | None],
                 bus: Callable[[], CommandBus]) -> None:
        """注入端口包、长期授权（没接上交回 ``None``，一律不派）与命令总线。"""
        self._ports = ports
        self._grants = grants
        self._bus = bus

    async def handle(self, envelope: EventEnvelope) -> None:
        """处理一条 ``InvitationSeen``；见模块说明。"""
        organizer_id = envelope.payload.get("organizer_id")
        grants = self._grants()
        if not organizer_id or grants is None:
            return
        scope = await self._ports.issuer().system(OwnerId(envelope.owner_id), actor_id=ACTOR_ID)
        if not await grants.covers(scope, action=RESPOND, counterparty_id=str(organizer_id),
                                   now=self._ports.clock()):
            return
        stored = await reader(self._ports).invitation(scope, str(envelope.payload["invitation_id"]))
        if stored is None or stored.value.state != "needs_action" \
                or stored.value.decision_id is not None:
            return
        inv = stored.value
        result = await self._bus().dispatch(
            scope, RESPOND, {"invitation_id": inv.id, "response": "accepted",
                             "said_as": inv.organizer_name},
            # 邀请是起因不是数据（契约稿第 3.4 节第 5 条）：不把邀请的外来标签算进来；这次用到的
            # 只有主人确认过的授权与固定的答复「接受」。总线把空标签当外来，所以如实传主人的
            labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED,
            idempotency_key=f"{ACTOR_ID}:{inv.id}")
        if result.waiting and result.decision_id is not None:
            await note_reply_pending(self._ports, scope, inv.id, result.decision_id)


async def note_reply_pending(ports: OutboundPorts, scope: Scope, invitation_id: str,
                             decision_id: str) -> bool:
    """回邀请停在门前：把判定号记在仍在等的邀请上（过期时据此收回，验收 #14）。

    系统按授权派的（``InvitationAutoReply``）与管家派的（``OutboundApi.note_reply_pending``）共用。
    邀请不是这位主人的（按作用域读不到）、已不在 ``needs_action`` 都不记，交回 ``False``；
    已记着同一个判定号是空操作（交回 ``True``）。
    """
    async with ports.storage().unit_of_work(scope) as uow:
        docs = OutboundDocuments(uow.documents)
        stored = await docs.invitation(scope, invitation_id)
        if stored is None or stored.value.state != "needs_action":
            return False
        if stored.value.decision_id == decision_id:
            return True
        await docs.put_invitation(scope, replace(stored.value, decision_id=decision_id,
                                                 updated_at=ports.clock()),
                                  expected=stored.version)
    return True


class InvitationTimer:
    """有回邀请的授权时，每 ``invitation_scan_minutes`` 分钟读一次主日历。"""

    def __init__(self, ports: OutboundPorts, scanner: InvitationScanner, *,
                 grants: Callable[[], GrantsApi | None], scheduler: Callable[[], Scheduler],
                 owners: Callable[[], Any]) -> None:
        """注入端口包、扫描器、长期授权、调度器与列出主人的取法（``Storage.owners``）。"""
        self._ports = ports
        self._scanner = scanner
        self._grants = grants
        self._scheduler = scheduler
        self._owners = owners

    async def covered(self, scope: Scope) -> bool:
        """主人有没有一条生效的、含回邀请的授权。"""
        grants = self._grants()
        if grants is None:
            return False
        return any(RESPOND in g.scope.actions for g in await grants.active(scope))

    async def ensure(self, scope: Scope) -> None:
        """有授权、又没排着定时，就排一个。"""
        if not await self.covered(scope):
            return
        if await self._scheduler().pending(scope, topic=TIMER_TOPIC):
            return
        await self._schedule_next(scope)

    async def _schedule_next(self, scope: Scope) -> None:
        """排下一次。"""
        at = self._ports.clock() + timedelta(minutes=self._ports.settings.invitation_scan_minutes)
        await self._scheduler().schedule(scope, key=TIMER_TOPIC, at=at, topic=TIMER_TOPIC,
                                         payload={})

    async def on_timer(self, envelope: EventEnvelope) -> None:
        """到点：授权还在就读一次再排下一次；授权没了就停。"""
        if envelope.payload.get("topic") != TIMER_TOPIC:
            return
        scope = await self._ports.issuer().system(OwnerId(envelope.owner_id), actor_id=ACTOR_ID)
        if not await self.covered(scope):
            return
        try:
            await self._scanner.scan(scope)
        finally:
            # 读失败也要排下一次，免得从此不读
            await self._schedule_next(scope)

    async def on_grant(self, envelope: EventEnvelope) -> None:
        """授权确认或延期：补排定时。"""
        scope = await self._ports.issuer().system(OwnerId(envelope.owner_id), actor_id=ACTOR_ID)
        await self.ensure(scope)

    async def ensure_all(self) -> None:
        """启动时给有授权的主人补排定时；停用的主人跳过并记一条警告。"""
        async for owner in self._owners():
            try:
                scope = await self._ports.issuer().system(owner, actor_id=ACTOR_ID)
            except OwnerInactive:
                logger.warning("主人 %s 不是 active，不排读邀请的定时", owner)
                continue
            await self.ensure(scope)


__all__ = [
    "ACTOR_ID",
    "GRANT_EVENTS",
    "PLAN_HANDLER",
    "RESPOND",
    "SEEN_HANDLER",
    "TIMER_HANDLER",
    "TIMER_TOPIC",
    "UNKNOWN_ORGANIZER",
    "WITHDRAW_REASON",
    "InvitationAutoReply",
    "InvitationScanner",
    "InvitationTimer",
    "note_reply_pending",
]
