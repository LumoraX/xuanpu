"""``GrantsService``：``GrantsApi`` 与闸门 ``GrantLookup`` 的真实现（设计稿第 5.2–5.3 节）。

- 改动与它的事件（``GrantProposed``、``GrantConfirmed``、``GrantExtended``、``GrantRevoked``）在同一
  事务里提交；定时在提交之后排（``match`` 自己比状态与到期，不靠定时器生效）。
- 复述只由结构生成：调用方的 ``summary`` 只按契约校验（1–120 字），存下的是 ``wording.summarize``
  生成的——模型的措辞改不了卡上写的范围。
- 确认、收回、延期、作废只许主人本人（``PermissionDeniedError``）；提出可以是管家，但本次输入带外来
  内容时抛 ``GrantInvalid``（R1 之外的第二道）。
- 读出时按当前时间折算状态：提出或生效的过了 ``until`` 读成 ``expired``。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ulid import ULID

from server.contexts.governance.api import (
    Grant,
    GrantInvalid,
    GrantNotFound,
)
from server.contexts.governance.domain.summary import check_summary
from server.contexts.governance.grants.adapters.documents import (
    GrantRecord,
    all_grants,
    iso,
    load,
    recent_uses,
    save,
)
from server.contexts.governance.grants.application.uses import mark_used
from server.contexts.governance.grants.domain.model import (
    check_extend,
    check_scope,
    move,
    with_schedule_cap,
)
from server.contexts.governance.grants.domain.wording import SUMMARY_MAX, summarize
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.policy import is_tainted
from server.kernel.scope import Label
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime, tzinfo

    from server.contexts.governance.api import GrantDraft, GrantEffect, GrantUse
    from server.contexts.governance.grants.application.lookup import GrantMatcher
    from server.contexts.governance.grants.application.timers import GrantTimers
    from server.contexts.governance.grants.domain.model import GrantLimits, Operation
    from server.kernel.gate.ports import GateRequest, GrantMatch
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage, UnitOfWork

_RETRIES = 5
_USES_MAX = 200


def effective(rec: GrantRecord, now: datetime) -> GrantRecord:
    """按此刻折算状态：提出或生效的过了 ``until`` 读成 ``expired``。"""
    grant = rec.grant
    if grant.state in ("proposed", "active") and now >= grant.scope.until:
        return replace(rec, grant=replace(grant, state="expired"))
    return rec


def new_grant_id() -> str:
    """新授权号：``grt_`` 加 ULID。"""
    return f"grt_{ULID()}"


def _owner_only(scope: Scope) -> None:
    """确认、收回、延期、作废只许主人本人。"""
    if scope.actor.kind != "owner":
        raise PermissionDeniedError("长期授权只能由主人本人确认、收回、延期或作废")


class GrantsService:
    """长期授权：提出、确认、收回、延期、作废、查找与记用到。"""

    def __init__(self, *, storage: Callable[[], Storage], matcher: GrantMatcher,
                 timers: GrantTimers, catalog: Callable[[], Mapping[str, frozenset[str]]],
                 clock: Callable[[], datetime], limits: GrantLimits,
                 allow_peer: bool = False) -> None:
        """注入存储、查找器、定时、OC 命令目录（现取）、时钟与上限。"""
        self._storage = storage
        self._matcher = matcher
        self._timers = timers
        self._catalog = catalog
        self._clock = clock
        self._limits = limits
        self._allow_peer = allow_peer

    @property
    def limits(self) -> GrantLimits:
        """上限（命令层取默认到期用）。"""
        return self._limits

    async def tz(self, scope: Scope) -> tzinfo:
        """主人当前时区（命令层把本地日期换成到期时刻用）。"""
        return await self._matcher.tz(scope)

    def effect_of(self, actions: Sequence[str]) -> GrantEffect:
        """由动作推授权效应：都是承诺为 ``commitment``，都是对外为 ``outward``。

        Raises:
            GrantInvalid: 有不是 OC 的命令，或承诺与对外混着（一条授权只有一种效应，分两条给）。
        """
        catalog = self._catalog()
        kinds: set[str] = set()
        for name in actions:
            effects = catalog.get(name)
            if not effects:
                raise GrantInvalid(f"actions：{name} 不是对外或承诺的命令，不能长期授权")
            kinds |= effects
        if kinds == {"commitment"}:
            return "commitment"
        if kinds == {"outward"}:
            return "outward"
        raise GrantInvalid("actions：回邀请（承诺）与发送（对外）要分两条授权")

    # ---- 读 ----

    async def records(self, scope: Scope) -> list[GrantRecord]:
        """这位主人全部授权（已折算状态），最早建的在前。"""
        now = self._clock()
        return [effective(r, now) for r in await all_grants(self._storage().documents, scope)]

    async def record(self, scope: Scope, grant_id: str) -> GrantRecord:
        """一条授权（已折算状态）；没有抛 ``GrantNotFound``。"""
        rec = await load(self._storage().documents, scope, grant_id)
        if rec is None:
            raise GrantNotFound(f"没有授权 {grant_id}")
        return effective(rec, self._clock())

    async def active(self, scope: Scope) -> list[Grant]:
        """生效中且未到期的授权，最早建的在前。"""
        return [r.grant for r in await self.records(scope) if r.grant.state == "active"]

    async def get(self, scope: Scope, grant_id: str) -> Grant | None:
        """按 id 取（已折算状态）；不存在或属于别的主人为 None。"""
        rec = await load(self._storage().documents, scope, grant_id)
        return None if rec is None else effective(rec, self._clock()).grant

    async def uses(self, scope: Scope, grant_id: str, *, limit: int = 50) -> list[GrantUse]:
        """用到记录，新的在前（至多 200 条）。"""
        await self.record(scope, grant_id)
        return await recent_uses(self._storage().documents, scope, grant_id,
                                 max(1, min(limit, _USES_MAX)))

    # ---- 提出与手动建 ----

    async def _prepare(self, scope: Scope, draft: GrantDraft, labels: Sequence[Label],
                       grant_id: str | None) -> Grant:
        """校验并造一条授权（状态 ``proposed``），复述由结构生成。"""
        if is_tainted(labels):
            raise GrantInvalid("source：外来内容不能提出长期授权")
        if not draft.summary.strip() or len(draft.summary) > SUMMARY_MAX:
            raise GrantInvalid("summary：复述要 1–120 字")
        now = self._clock()
        tz = await self._matcher.tz(scope)
        grant_scope = with_schedule_cap(draft.scope)
        check_scope(grant_scope, catalog=self._catalog(), now=now, tz=tz, limits=self._limits,
                    allow_peer=self._allow_peer)
        live = [r for r in await self.records(scope) if r.grant.state in ("proposed", "active")]
        if len(live) >= self._limits.max_grants:
            raise GrantInvalid(f"too_many：生效与待确认的授权至多 {self._limits.max_grants} 条")
        summary = summarize(grant_scope, tz)
        try:
            check_summary(summary)
        except ValueError as exc:
            raise GrantInvalid(f"summary：{exc}") from exc
        return Grant(id=grant_id or new_grant_id(), scope=grant_scope, summary=summary, state="proposed",
                     source_message_id=draft.source_message_id, created_at=now,
                     confirmed_at=None, revoked_at=None,
                     label=Label(scope.compartment, "owner"))

    async def propose(self, scope: Scope, draft: GrantDraft, *,
                      labels: Sequence[Label] = (), grant_id: str | None = None) -> Grant:
        """提出一条授权（→ ``proposed``），同一事务发 ``GrantProposed``；排「提议作废」。

        ``grant_id`` 是命令层先生成、已登记了撤回的号（契约之外的关键字参数）；不给就现生成。
        """
        grant = await self._prepare(scope, draft, labels, grant_id)
        rec = GrantRecord(grant=grant, version=0, owner_tz=str(await self._matcher.tz(scope)))
        async with self._storage().unit_of_work(scope) as uow:
            rec = await save(uow.documents, scope, rec, new=True)
            uow.events.append("governance.GrantProposed", {
                "grant_id": grant.id, "summary": grant.summary, "effect": grant.scope.effect,
                "actions": list(grant.scope.actions), "until": iso(grant.scope.until),
                "source_message_id": grant.source_message_id}, label=grant.label)
        await self._timers.arm_proposal(scope, rec)
        return rec.grant

    async def create(self, scope: Scope, draft: GrantDraft, *,
                     labels: Sequence[Label] = (), grant_id: str | None = None) -> Grant:
        """主人在「更多」里手动给一条：即刻生效，同一事务发 ``GrantConfirmed``。"""
        _owner_only(scope)
        grant = await self._prepare(scope, draft, labels, grant_id)
        now = self._clock()
        grant = replace(grant, state="active", confirmed_at=now)
        rec = GrantRecord(grant=grant, version=0, owner_tz=str(await self._matcher.tz(scope)))
        async with self._storage().unit_of_work(scope) as uow:
            rec = await save(uow.documents, scope, rec, new=True)
            uow.events.append("governance.GrantConfirmed",
                              {"grant_id": grant.id, "until": iso(grant.scope.until)},
                              label=grant.label)
        await self._timers.arm_active(scope, rec, now=now, tz=await self._matcher.tz(scope))
        return rec.grant

    # ---- 主人改状态 ----

    async def _change(self, scope: Scope, grant_id: str,
                      apply: Callable[[GrantRecord, datetime], GrantRecord],
                      emit: Callable[[UnitOfWork, GrantRecord], None]) -> GrantRecord:
        """读、改、按版本写回并发事件；版本冲突（并发的用到）重读再来。"""
        _owner_only(scope)
        for _ in range(_RETRIES):
            rec = await self.record(scope, grant_id)
            updated = apply(rec, self._clock())
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    saved = await save(uow.documents, scope, updated)
                    emit(uow, saved)
            except VersionConflict:
                continue
            return saved
        raise VersionConflict(f"授权 {grant_id} 争用过多，稍后再试")

    @staticmethod
    def _moved(op: Operation, stamp: str) -> Callable[[GrantRecord, datetime], GrantRecord]:
        """按状态机迁移一步并在 ``stamp``（``confirmed_at`` 或 ``revoked_at``）记下此刻的改法。"""

        def apply(rec: GrantRecord, now: datetime) -> GrantRecord:
            """迁移并记时刻。"""
            grant = replace(rec.grant, state=move(rec.grant.state, op))
            if stamp == "confirmed_at":
                return replace(rec, grant=replace(grant, confirmed_at=now))
            return replace(rec, grant=replace(grant, revoked_at=now))

        return apply

    async def confirm(self, scope: Scope, grant_id: str) -> Grant:
        """主人确认（→ ``active``），到期日按卡上写的不重算；排到期、提醒与定期。"""
        rec = await self._change(
            scope, grant_id, self._moved("confirm", "confirmed_at"),
            lambda uow, r: uow.events.append("governance.GrantConfirmed", {
                "grant_id": r.grant.id, "until": iso(r.grant.scope.until)}, label=r.grant.label))
        await self._timers.arm_active(scope, rec, now=self._clock(),
                                      tz=await self._matcher.tz(scope))
        return rec.grant

    async def revoke(self, scope: Scope, grant_id: str) -> Grant:
        """主人收回（→ ``revoked``），立即生效；定时全部取消。"""
        rec = await self._change(
            scope, grant_id, self._moved("revoke", "revoked_at"),
            lambda uow, r: uow.events.append("governance.GrantRevoked",
                                             {"grant_id": r.grant.id}, label=r.grant.label))
        await self._timers.disarm(scope, grant_id)
        return rec.grant

    async def extend(self, scope: Scope, grant_id: str, until: datetime) -> Grant:
        """主人延期（生效的、到期的都行），从延期那天算至多 ``max_days`` 天；不改范围。"""
        _owner_only(scope)
        check_extend(until, self._clock(), self._limits)

        def apply(rec: GrantRecord, now: datetime) -> GrantRecord:
            """迁到 ``active``、换到期日、记延期时刻；没确认过的这次算确认。"""
            grant = rec.grant
            state = move(grant.state, "extend")
            return replace(rec, extended_at=now, grant=replace(
                grant, state=state, scope=replace(grant.scope, until=until),
                confirmed_at=grant.confirmed_at or now))

        before = await self.record(scope, grant_id)

        def emit(uow: UnitOfWork, r: GrantRecord) -> None:
            """延期一条；从没确认过的（作废的提议）这次算确认，另发 ``GrantConfirmed``。"""
            if before.grant.confirmed_at is None:
                uow.events.append("governance.GrantConfirmed", {
                    "grant_id": r.grant.id, "until": iso(until)}, label=r.grant.label)
            uow.events.append("governance.GrantExtended", {
                "grant_id": r.grant.id, "until": iso(until)}, label=r.grant.label)

        rec = await self._change(scope, grant_id, apply, emit)
        await self._timers.arm_active(scope, rec, now=self._clock(),
                                      tz=await self._matcher.tz(scope))
        return rec.grant

    async def discard(self, scope: Scope, grant_id: str) -> None:
        """主人作废一条还没确认的提议：删掉文档、取消定时（只改 ``proposed`` 的）。"""
        _owner_only(scope)
        rec = await self.record(scope, grant_id)
        move(rec.grant.state, "discard")
        async with self._storage().unit_of_work(scope) as uow:
            await uow.documents.delete(scope, "governance.grant", grant_id,
                                       expected_version=rec.version)
        await self._timers.disarm(scope, grant_id)

    # ---- GrantLookup ----

    async def match(self, request: GateRequest, *, now: datetime) -> GrantMatch | None:
        """转 ``GrantMatcher.match``。"""
        return await self._matcher.match(request, now=now)

    async def covers(self, scope: Scope, *, action: str, counterparty_id: str,
                     now: datetime) -> bool:
        """转 ``GrantMatcher.covers``。"""
        return await self._matcher.covers(scope, action=action, counterparty_id=counterparty_id,
                                          now=now)

    async def mark_used(self, uow: UnitOfWork, scope: Scope, match: GrantMatch, *,
                        decision_id: str, action: str, counterparty_ids: tuple[str, ...],
                        now: datetime) -> bool:
        """转 ``uses.mark_used``（闸门判定的同一事务里）。"""
        return await mark_used(self._matcher, uow, scope, match, decision_id=decision_id,
                               action=action, counterparty_ids=counterparty_ids, now=now)


__all__ = ["GrantsService", "effective", "new_grant_id"]
