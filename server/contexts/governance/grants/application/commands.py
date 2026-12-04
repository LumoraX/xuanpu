"""长期授权命令的处理函数（设计稿第 4 节命令表、契约稿第 13.2 节）。

- 只许主人的（``create``、``confirm``、``revoke``、``extend``、``discard_proposal``）先自查执行者是主人
  本人，不是抛 ``PermissionDeniedError``——拒绝清单之外的第二道（契约稿第 12.3 节）；
- ``propose`` 认管家（经管家扩展的 ``TurnHandle.run``）也认主人；把 ``ctx.labels`` 交给服务，外来内容
  抛 ``GrantInvalid``；
- 要撤回的两条（``create`` → ``grants.revoke``、``propose`` → ``grants.discard_proposal``）先生成授权号、
  登记撤回，再建；建不成就丢掉句柄、原样抛出；
- 称呼逐个经 ``OutboundDirectory.resolve`` 认，恰好一个才成 ``contact`` 规则；
- 到期是主人本地日期的 23:59:59（不超过现在加 ``max_days``）；``propose`` 不填默认 90 天；
- 「时间表只给对外的授权」在这里判（契约层允许承诺类带时间表）。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING, Any

import anyio

from server.contexts.governance.api import (
    CounterpartyRule,
    GrantCondition,
    GrantDraft,
    GrantInvalid,
    GrantSchedule,
    GrantScope,
)
from server.contexts.governance.grants.adapters.documents import iso
from server.contexts.governance.grants.application.service import new_grant_id
from server.contexts.governance.grants.domain.model import (
    check_schedule_effect,
    default_until,
)
from server.contexts.governance.grants.forms import (
    ExtendInput,
    GrantInput,
    GrantTarget,
    ListParams,
    ProposeInput,
    UsesParams,
    grant_json,
    query,
    spec,
)
from server.kernel.commands import CommandResult
from server.kernel.errors import PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import date, tzinfo

    from pydantic import BaseModel

    from server.contexts.governance.api import Grant
    from server.contexts.governance.grants.application.service import GrantsService
    from server.kernel.commands import CommandContext, CommandSpec, QuerySpec
    from server.kernel.connectors.outbound import OutboundChannel, OutboundDirectory
    from server.kernel.gate.ports import UndoHandle, UndoRegistry
    from server.kernel.scope import Scope

_CHANNELS: dict[str, OutboundChannel] = {
    "outbound.respond_invite": "invite", "outbound.send_invite": "invite",
    "outbound.send_mail": "mail", "outbound.send_message": "message",
}
_END_OF_DAY = time(23, 59, 59)
_LABEL_MAX = 20
"""对象说法至多几个字（复述至多 120 字，要放得下到期日）。"""


def owner_only(scope: Scope) -> None:
    """确认、收回、延期、作废、手动建只许主人本人。"""
    if scope.actor.kind != "owner":
        raise PermissionDeniedError("长期授权只能由主人本人建、确认、收回、延期或作废")


def end_of_day(day: date, tz: tzinfo, now: datetime, max_days: int) -> datetime:
    """主人本地日期的 23:59:59；最后能给的那一天（现在加 ``max_days`` 天所在的本地日）到那一刻为止。

    Raises:
        GrantInvalid: 日期晚于最后能给的那一天（不悄悄截短成一年）。
    """
    latest = now + timedelta(days=max_days)
    if day > latest.astimezone(tz).date():
        raise GrantInvalid(f"until：到期不能超过 {max_days} 天")
    return min(datetime.combine(day, _END_OF_DAY, tzinfo=tz), latest)


def _conditions(payload: GrantInput) -> tuple[GrantCondition, ...]:
    """表单的三种条件 → ``GrantCondition``。"""
    out: list[GrantCondition] = []
    if payload.no_conflict:
        out.append(GrantCondition("no_conflict", {}))
    if payload.working_hours is not None:
        start, end = payload.working_hours.split("-")
        out.append(GrantCondition("working_hours", {"start": start, "end": end,
                                                    "weekdays": payload.weekdays}))
    if payload.max_per_week is not None:
        out.append(GrantCondition("max_per_week", {"n": str(payload.max_per_week)}))
    return tuple(out)


def _schedule(payload: GrantInput) -> GrantSchedule | None:
    """表单的时间表字段 → ``GrantSchedule``；没选种类为 None（其余字段也不许填）。"""
    if payload.schedule_kind is None:
        if any(v is not None for v in (payload.schedule_day, payload.schedule_at,
                                       payload.schedule_brief, payload.schedule_on)):
            raise GrantInvalid("schedule：先选定期的种类（每周、每月、一次）")
        return None
    if payload.schedule_at is None or payload.schedule_brief is None:
        raise GrantInvalid("schedule：定期要写几点、办什么")
    day = 0 if payload.schedule_kind == "once" else payload.schedule_day
    if day is None:
        raise GrantInvalid("schedule：每周、每月要写周几或几号")
    return GrantSchedule(kind=payload.schedule_kind, at=payload.schedule_at, day=day,
                         brief=payload.schedule_brief, on=payload.schedule_on)


class GrantCommands:
    """六条命令的处理函数。"""

    def __init__(self, *, service: Callable[[], GrantsService],
                 directory: Callable[[], OutboundDirectory], undo: Callable[[], UndoRegistry],
                 clock: Callable[[], datetime]) -> None:
        """注入服务、认人目录、撤回登记处与时钟。"""
        self._service = service
        self._directory = directory
        self._undo = undo
        self._clock = clock

    async def _rules(self, scope: Scope, payload: GrantInput) -> tuple[CounterpartyRule, ...]:
        """称呼逐个认成 ``contact`` 规则，再加上关系规则；都没有抛「对谁？」。"""
        names = [n.strip() for n in payload.people.replace("，", ",").split(",") if n.strip()]
        channels = {_CHANNELS[a] for a in payload.actions}
        channel = next(iter(channels)) if len(channels) == 1 else None
        rules: list[CounterpartyRule] = []
        for name in names:
            if len(name) > _LABEL_MAX:
                raise GrantInvalid(f"people：称呼至多 {_LABEL_MAX} 字")
            found = await self._directory().resolve(scope, name, channel=channel)
            if len(found) != 1:
                raise GrantInvalid(f"people：「{name}」认出 {len(found)} 位，要恰好一位"
                                   "（换个称呼，或先在「人与关系」里理清）")
            rules.append(CounterpartyRule("contact", found[0].contact_id, name))
        if payload.relation is not None:
            label = payload.relation_label or payload.relation.removeprefix("rel.")
            rules.append(CounterpartyRule("relation", payload.relation, label))
        if not rules:
            raise GrantInvalid("people：要写对谁（称呼或关系）")
        return tuple(rules)

    async def _draft(self, scope: Scope, payload: GrantInput, *, until: date | None,
                     summary: str, source: str | None) -> GrantDraft:
        """表单 → 草稿（效应由动作推，到期按主人本地日期，时间表只给对外的）。"""
        service = self._service()
        now = self._clock()
        tz = await service.tz(scope)
        if until is None:
            until = default_until(now, service.limits).astimezone(tz).date()
        due = end_of_day(until, tz, now, service.limits.max_days)
        grant_scope = GrantScope(
            effect=service.effect_of(payload.actions), actions=tuple(payload.actions),
            counterparty_rules=await self._rules(scope, payload),
            conditions=_conditions(payload), until=due, schedule=_schedule(payload))
        check_schedule_effect(grant_scope)
        return GrantDraft(scope=grant_scope, summary=summary, source_message_id=source)

    async def _with_undo(self, scope: Scope, command: str, summary: str,
                         make: Callable[[str], Awaitable[Grant]]) -> CommandResult:
        """先生成号、登记撤回，再建；建不成丢掉句柄、原样抛出。"""
        grant_id = new_grant_id()
        handle: UndoHandle = await self._undo().register(
            scope, command=command, inverse={"grant_id": grant_id}, summary=summary)
        try:
            grant = await make(grant_id)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await self._undo().discard(scope, handle.undo_id)
            raise
        rec = await self._service().record(scope, grant.id)
        return CommandResult(ok=True, data=grant_json(rec), undo=handle)

    async def create(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人手动给一条，即刻生效；撤回即收回。"""
        assert isinstance(payload, GrantInput)
        owner_only(scope)
        draft = await self._draft(scope, payload, until=payload.until, summary="手动给的授权",
                                  source=None)
        return await self._with_undo(
            scope, "grants.revoke", "收回这条长期授权",
            lambda gid: self._service().create(scope, draft, labels=ctx.labels, grant_id=gid))

    async def propose(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """复述成一张待确认的卡；撤回即作废这条提议。调用方的复述只作参考，存的是生成的。"""
        assert isinstance(payload, ProposeInput)
        draft = await self._draft(scope, payload, until=payload.until,
                                  summary=(payload.summary or "管家复述的授权")[:120],
                                  source=payload.source_message_id)
        return await self._with_undo(
            scope, "grants.discard_proposal", "作废这条授权提议",
            lambda gid: self._service().propose(scope, draft, labels=ctx.labels, grant_id=gid))

    async def _state(self, scope: Scope, grant_id: str,
                     act: Callable[[], Awaitable[Any]]) -> CommandResult:
        """只许主人的状态命令：做完交回最新的视图。"""
        owner_only(scope)
        await act()
        return CommandResult(ok=True, data=grant_json(await self._service().record(scope,
                                                                                   grant_id)))

    async def confirm(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人确认管家复述的卡。"""
        assert isinstance(payload, GrantTarget)
        return await self._state(scope, payload.grant_id,
                                 lambda: self._service().confirm(scope, payload.grant_id))

    async def revoke(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人收回，立即生效。"""
        assert isinstance(payload, GrantTarget)
        return await self._state(scope, payload.grant_id,
                                 lambda: self._service().revoke(scope, payload.grant_id))

    async def extend(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人延期到某天（本地 23:59:59）。"""
        assert isinstance(payload, ExtendInput)
        owner_only(scope)
        service = self._service()
        until = end_of_day(payload.until, await service.tz(scope), self._clock(),
                           service.limits.max_days)
        return await self._state(scope, payload.grant_id,
                                 lambda: service.extend(scope, payload.grant_id, until))

    async def discard_proposal(self, scope: Scope, payload: BaseModel,
                               ctx: CommandContext) -> CommandResult:
        """主人作废一条还没确认的提议（也是撤回 ``propose`` 的反向命令）。"""
        assert isinstance(payload, GrantTarget)
        owner_only(scope)
        await self._service().discard(scope, payload.grant_id)
        return CommandResult(ok=True, data={"grant_id": payload.grant_id, "discarded": True,
                                            "at": iso(self._clock())})


def command_specs(commands: GrantCommands) -> list[CommandSpec]:
    """本线六条命令（含两条反向命令）。"""
    c = commands
    return [
        spec("grants.create", GrantInput, c.create, ("给一条长期授权", "Give a standing grant"),
             "create", undoable=True),
        spec("grants.confirm", GrantTarget, c.confirm,
             ("确认长期授权", "Confirm a standing grant"), "modify", undoable=False),
        spec("grants.revoke", GrantTarget, c.revoke, ("收回长期授权", "Revoke a standing grant"),
             "modify", undoable=False),
        spec("grants.extend", ExtendInput, c.extend, ("给长期授权延期", "Extend a standing grant"),
             "modify", undoable=False),
        spec("grants.propose", ProposeInput, c.propose,
             ("复述一条待确认的长期授权", "Propose a standing grant"), "create", undoable=True),
        spec("grants.discard_proposal", GrantTarget, c.discard_proposal,
             ("作废一条授权提议", "Discard a grant proposal"), "delete", undoable=False),
    ]


def query_specs(service: Callable[[], GrantsService]) -> list[QuerySpec]:
    """本线两条查询：``grants.list``、``grants.uses``。"""

    async def listing(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """按状态列授权，或只取一条（不认识抛 ``GrantNotFound``）。"""
        assert isinstance(params, ListParams)
        if params.grant_id is not None:
            return {"grants": [grant_json(await service().record(scope, params.grant_id))]}
        recs = await service().records(scope)
        if params.state != "all":
            recs = [r for r in recs if r.grant.state == params.state]
        return {"grants": [grant_json(r) for r in recs]}

    async def uses(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """一条授权的用到记录，新的在前。"""
        assert isinstance(params, UsesParams)
        found = await service().uses(scope, params.grant_id, limit=params.limit)
        return {"uses": [{"at": iso(u.at), "decision_id": u.decision_id, "action": u.action,
                          "counterparty_ids": list(u.counterparty_ids)} for u in found]}

    return [query("grants.list", ListParams, listing), query("grants.uses", UsesParams, uses)]


__all__ = ["GrantCommands", "command_specs", "end_of_day", "owner_only", "query_specs"]
