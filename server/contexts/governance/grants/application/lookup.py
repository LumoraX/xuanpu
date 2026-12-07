"""``GrantLookup.match`` 与 ``GrantsApi.covers``（设计稿第 5.3 节）：只读，不写、不发事件、不出网。

本模块对闸门事务的承诺：

- ``match`` 只读本主人的 ``governance.grant``，同样的请求、时刻与库交回同样的结果；
- 读日程、记忆出错照常往外抛（判定失败、命令不动手），不吞成「没有授权」也不吞成「命中」；
- 收回与到期立即生效：自己比较状态与 ``until``，不等定时器；
- 带外来标签或 ``origin == EXTERNAL_DERIVED`` 的请求直接交回 None（R11 本不会问到，双保险）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.governance.grants.adapters.documents import (
    GRANTS,
    GrantRecord,
    all_grants,
    uses_since,
)
from server.contexts.governance.grants.domain.conditions import (
    busy_overlap,
    contact_matches,
    in_working_hours,
    peer_matches,
    relation_applies,
    relation_holds,
    week_start,
)
from server.kernel.gate.policy import is_tainted
from server.kernel.gate.ports import GrantMatch, Origin

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime, tzinfo

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.governance.api import CounterpartyRule, Grant
    from server.contexts.memory.api import MemoryApi
    from server.kernel.gate.ports import GateFacts, GateRequest
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage

GRANTABLE = frozenset({"outward", "commitment"})
"""能被授权覆盖的请求效应；钱、审批与别的请求不去查授权。"""


class GrantMatcher:
    """按本主人生效的授权判一次请求；对象规则与 ``covers`` 共用。"""

    def __init__(self, *, storage: Callable[[], Storage], agenda: Callable[[], AgendaApi],
                 memory: Callable[[], MemoryApi], profiles: Callable[[], OwnerProfiles],
                 allow_peer: bool = False) -> None:
        """注入存储、日程（``no_conflict``）、记忆（``relation``）与主人资料（时区）。"""
        self._storage = storage
        self._agenda = agenda
        self._memory = memory
        self._profiles = profiles
        self._allow_peer = allow_peer

    async def tz(self, scope: Scope) -> tzinfo:
        """主人当前时区。"""
        return ZoneInfo((await self._profiles().profile(scope)).timezone)

    async def candidates(self, scope: Scope, action: str, now: datetime) -> list[GrantRecord]:
        """此刻生效、``actions`` 含 ``action`` 的授权，最早建的在前。"""
        docs = self._storage().documents
        found = await all_grants(docs, scope, where={"state": "active"})
        return [r for r in found if now < r.grant.scope.until and action in r.grant.scope.actions]

    async def match(self, request: GateRequest, *, now: datetime) -> GrantMatch | None:
        """第一条效应、对象、条件全中的授权（几条都中取最早建的）；没有交回 None。"""
        facts = request.facts
        if request.effect.value not in GRANTABLE or facts is None or not facts.counterparty:
            return None
        if is_tainted(request.input_labels) or request.origin == Origin.EXTERNAL_DERIVED:
            return None
        scope = request.scope
        for rec in await self.candidates(scope, request.action, now):
            grant = rec.grant
            if grant.scope.effect != request.effect.value:
                continue
            if await self._everyone_ok(scope, grant, facts) \
                    and await self._conditions_hold(scope, rec, facts, now):
                return GrantMatch(grant.id, grant.summary, rec.version)
        return None

    async def covers(self, scope: Scope, *, action: str, counterparty_id: str,
                     now: datetime) -> bool:
        """只看对象规则：有一条生效授权认这个对方就真（开工前评审 R4）。"""
        for rec in await self.candidates(scope, action, now):
            if await self.party_ok(scope, rec.grant, counterparty_id):
                return True
        return False

    async def party_ok(self, scope: Scope, grant: Grant, counterparty_id: str) -> bool:
        """对方满足这条授权至少一条对象规则；``peer`` 规则只在同隔间内生效。"""
        same_compartment = grant.label.compartment == scope.compartment
        for rule in grant.scope.counterparty_rules:
            if rule.kind == "peer" and not same_compartment:
                continue
            if await self._rule_ok(scope, rule, counterparty_id):
                return True
        return False

    async def _rule_ok(self, scope: Scope, rule: CounterpartyRule, counterparty_id: str) -> bool:
        """``contact`` 全等；第三版下 ``peer`` 全等；``relation`` 只对记忆实体查一跳可信关系。"""
        if contact_matches(rule, counterparty_id):
            return True
        if self._allow_peer and peer_matches(rule, counterparty_id):
            return True
        if not relation_applies(rule, counterparty_id):
            return False
        found = await self._memory().related(scope, entity_id=counterparty_id, hops=1)
        rows = [(r.subject_id, r.predicate, r.object_id, r.provenance, r.label.trust, r.hops)
                for r in found]
        return relation_holds(rows, counterparty_id=counterparty_id, predicate=rule.ref)

    async def _everyone_ok(self, scope: Scope, grant: Grant, facts: GateFacts) -> bool:
        """每个对方都被认。"""
        for party in facts.counterparty:
            if not await self.party_ok(scope, grant, party.contact_id):
                return False
        return True

    async def _conditions_hold(self, scope: Scope, rec: GrantRecord, facts: GateFacts,
                               now: datetime) -> bool:
        """每个条件都成立。"""
        for cond in rec.grant.scope.conditions:
            if cond.kind not in ("no_conflict", "working_hours", "max_per_week"):
                return False  # 不认识的条件判不了：不成立，宁可停在门前
            if cond.kind == "no_conflict" and not await self._free(scope, facts):
                return False
            if cond.kind == "working_hours" \
                    and not in_working_hours(cond.params, facts.window, await self.tz(scope)):
                return False
        return await self.under_cap(self._storage().documents, scope, rec, now)

    async def _free(self, scope: Scope, facts: GateFacts) -> bool:
        """窗口里没有忙的日程（被回应的邀请自己不算）；没窗口不成立。"""
        if facts.window is None:
            return False
        start, end = facts.window
        events = await self._agenda().list_events(scope, start, end)
        rows = [(e.id, e.start, e.end, e.busy) for e in events]
        return not busy_overlap(rows, facts.window, facts.answers)

    async def under_cap(self, docs: DocumentStore, scope: Scope, rec: GrantRecord,
                        now: datetime) -> bool:
        """``max_per_week`` 还没用满（本周按主人时区周一起）。"""
        for cond in rec.grant.scope.conditions:
            if cond.kind != "max_per_week":
                continue
            start = week_start(now, await self.tz(scope))
            if await uses_since(docs, scope, rec.grant.id, start) >= int(cond.params["n"]):
                return False
        return True


__all__ = ["GRANTABLE", "GRANTS", "GrantMatcher"]
