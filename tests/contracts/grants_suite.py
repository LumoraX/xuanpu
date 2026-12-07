"""长期授权的契约套件（契约稿第 5、11.1 节）：假实现在 W3-0 跑，N2 的真实现继承同一个类再跑一遍。

用法：继承 ``GrantsContract``，实现一个钩子：

- ``make_grants(storage, agenda, memory, clock, profiles, oc_actions)``：交回同时满足 ``GrantsApi`` 与
  ``GrantLookup`` 的实现。授权与用到存在 ``storage`` 里（并发 ``mark_used`` 的用例在同一份存储上开
  ``unit_of_work``）；``relation`` 规则经 ``memory.related`` 查，``no_conflict`` 经 ``agenda.list_events`` 查，
  ``working_hours``、``max_per_week`` 按 ``profiles`` 里主人的时区；``oc_actions`` 是 OC 命令名
  （开工前收口 C3）。

时钟起点 ``2026-12-01T02:00Z``（上海周二 10:00）。本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，
pytest 不会单独收集它。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest

from server.contexts.governance.api import (
    CounterpartyRule,
    GrantCondition,
    GrantDraft,
    GrantInvalid,
    GrantNotFound,
    GrantSchedule,
    GrantScope,
    GrantStateConflict,
    GrantUse,
)
from server.contexts.memory.api import AssertionDraft, Entity
from server.kernel.errors import ConflictError, PermissionDeniedError
from server.kernel.gate.ports import Counterparty, EffectClass, GateFacts, GateRequest, Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.agenda import FakeAgenda
from tests.fakes.memory import FakeMemory
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.governance.api import Grant, GrantsApi
    from server.contexts.memory.api import MemoryApi
    from server.kernel.gate.ports import GrantLookup, GrantMatch
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

A = scope_for("own_a")
B = scope_for("own_b")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
T0 = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
"""上海 2026-12-01（周二）10:00。"""
OC = frozenset({"outbound.send_mail", "outbound.send_message", "outbound.send_invite",
                "outbound.respond_invite"})
RESPOND = "outbound.respond_invite"
ZHOU = "fake.contact:1"
COMMITMENT = EffectClass.COMMITMENT
OUTWARD = EffectClass.OUTWARD


def draft_for(*refs: str, effect: str = "commitment", actions: tuple[str, ...] = (RESPOND,),
              conditions: tuple[GrantCondition, ...] = (), until: datetime | None = None,
              rules: tuple[CounterpartyRule, ...] | None = None,
              schedule: GrantSchedule | None = None,
              summary: str = "老周约的会直接接") -> GrantDraft:
    """造一份授权草稿：缺省对 ``refs`` 里每个联系人一条 ``contact`` 规则，到 ``T0 + 30 天``。"""
    rules = rules if rules is not None else tuple(CounterpartyRule("contact", r, "老周")
                                                  for r in (refs or (ZHOU,)))
    scope = GrantScope(effect=cast("Any", effect), actions=actions, counterparty_rules=rules,
                       conditions=conditions, until=until or T0 + timedelta(days=30),
                       schedule=schedule)
    return GrantDraft(scope=scope, summary=summary, source_message_id="msg_1")


def req(effect: EffectClass = COMMITMENT, action: str = RESPOND, *,
        cp: tuple[str, ...] = (ZHOU,), window: tuple[datetime, datetime] | None = None,
        answers: str | None = None, scope: Scope = BUTLER) -> GateRequest:
    """造一次管家的闸门请求；``cp`` 是对方的 ``contact_id``，为空即没有对方。"""
    facts = GateFacts(counterparty=tuple(Counterparty(c, "老周") for c in cp), window=window,
                      answers=answers, reply="accepted")
    return GateRequest(scope=scope, effect=effect, action=action, target=cp[0] if cp else None,
                       input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED,
                       summary="回老周的邀请", change="none", facts=facts)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """2026-12 的某个 UTC 时刻。"""
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


class GrantsContract:
    """``GrantsApi`` 与 ``GrantLookup`` 的契约用例。"""

    def make_grants(self, storage: Storage, agenda: AgendaApi, memory: MemoryApi,
                    clock: Callable[[], datetime], profiles: OwnerProfiles,
                    oc_actions: frozenset[str]) -> Any:
        """钩子：交回同时满足 ``GrantsApi`` 与 ``GrantLookup`` 的实现。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一份新的存储、日程、记忆与可拨的时钟。"""
        self.now = T0
        self.storage = MemoryStorage(clock=lambda: self.now)
        self.profiles = FakeOwnerProfiles(timezone="Asia/Shanghai")
        self.agenda = FakeAgenda(self.storage, profiles=self.profiles, clock=lambda: self.now)
        self.memory = FakeMemory(self.storage, clock=lambda: self.now)
        made = self.make_grants(self.storage, self.agenda, self.memory, lambda: self.now,
                                self.profiles, OC)
        self.api: GrantsApi = made
        self.lookup: GrantLookup = made

    async def _active(self, draft: GrantDraft) -> Grant:
        """管家提出、主人确认，交回生效的授权。"""
        g = await self.api.propose(BUTLER, draft)
        return await self.api.confirm(A, g.id)

    async def _use(self, m: GrantMatch, decision_id: str = "dec_1",
                   now: datetime | None = None) -> bool:
        """在一个事务里记一次用到；提交时的版本冲突也算没用上。"""
        try:
            async with self.storage.unit_of_work(BUTLER) as uow:
                return await self.lookup.mark_used(
                    uow, BUTLER, m, decision_id=decision_id, action=RESPOND,
                    counterparty_ids=(ZHOU,), now=now or self.now)
        except ConflictError:
            return False

    # ---- 提出与确认 ----

    async def test_propose_then_confirm_by_owner_only(self) -> None:
        """管家提出 → proposed；主人确认 → active，确认时间是现在，出现在 ``active`` 里。"""
        g = await self.api.propose(BUTLER, draft_for())
        assert g.state == "proposed" and g.id.startswith("grt_") and g.created_at == T0
        assert await self.api.active(A) == []
        g = await self.api.confirm(A, g.id)
        assert g.state == "active" and g.confirmed_at == T0
        assert [x.id for x in await self.api.active(A)] == [g.id]

    async def test_butler_confirm_denied(self) -> None:
        """管家不能确认、收回、延期。"""
        proposed = await self.api.propose(BUTLER, draft_for())
        with pytest.raises(PermissionDeniedError):
            await self.api.confirm(BUTLER, proposed.id)
        g = await self.api.confirm(A, proposed.id)
        with pytest.raises(PermissionDeniedError):
            await self.api.revoke(BUTLER, g.id)
        with pytest.raises(PermissionDeniedError):
            await self.api.extend(BUTLER, g.id, T0 + timedelta(days=60))
        assert (await self.api.get(A, g.id)) == g

    async def test_tainted_propose_invalid(self) -> None:
        """本次输入带外来内容不能提出授权；只有主人的内容可以。"""
        with pytest.raises(GrantInvalid):
            await self.api.propose(BUTLER, draft_for(), labels=(OWNER_LABEL, EXTERNAL_LABEL))
        g = await self.api.propose(BUTLER, draft_for(), labels=(OWNER_LABEL,))
        assert g.state == "proposed"

    async def test_until_required_max_365(self) -> None:
        """到期时间要晚于现在、不超过现在加 365 天；延期同理。"""
        for bad in (T0 + timedelta(days=366), T0 - timedelta(seconds=1), T0):
            with pytest.raises(GrantInvalid):
                await self.api.propose(BUTLER, draft_for(until=bad))
        g = await self._active(draft_for(until=T0 + timedelta(days=365)))
        with pytest.raises(GrantInvalid):
            await self.api.extend(A, g.id, T0 + timedelta(days=366))
        longer = await self.api.extend(A, g.id, T0 + timedelta(days=200))
        assert longer.scope.until == T0 + timedelta(days=200) and longer.state == "active"

    async def test_non_oc_action_invalid(self) -> None:
        """``actions`` 只许 OC 命令，且不能为空。"""
        for actions in (("agenda.create_todo",), (RESPOND, "agenda.create_todo"), ()):
            with pytest.raises(GrantInvalid):
                await self.api.propose(BUTLER, draft_for(actions=actions))

    async def test_summary_required_max_120(self) -> None:
        """复述不能为空、不超过 120 字。"""
        for summary in ("", "  ", "字" * 121):
            with pytest.raises(GrantInvalid):
                await self.api.propose(BUTLER, draft_for(summary=summary))
        assert (await self.api.propose(BUTLER, draft_for(summary="字" * 120))).summary

    async def test_peer_rule_invalid(self) -> None:
        """第二版下 ``peer`` 规则提出即拒；没有对象规则构造即拒。"""
        with pytest.raises(GrantInvalid):
            await self.api.propose(
                BUTLER, draft_for(rules=(CounterpartyRule("peer", "xp:other", "另一个玄圃"),))
            )
        with pytest.raises(GrantInvalid):
            draft_for(rules=())

    async def test_money_and_approval_never_grantable(self) -> None:
        """钱与审批不能长期授权：构造即拒；动钱的请求永远查不到授权。"""
        for effect in ("money", "approval", "owner_domain"):
            with pytest.raises(GrantInvalid):
                draft_for(effect=effect)
        await self._active(draft_for())
        await self._active(draft_for(effect="outward"))
        for effect in (EffectClass.MONEY, EffectClass.APPROVAL):
            assert await self.lookup.match(req(effect), now=T0) is None

    async def test_schedule_once_requires_on(self) -> None:
        """``once`` 要日期且 day 为 0；``weekly`` 不给日期；日期不晚于到期那天。"""
        with pytest.raises(GrantInvalid):
            GrantSchedule("once", "09:00", 0, "催老周交稿")
        with pytest.raises(GrantInvalid):
            GrantSchedule("weekly", "09:00", 1, "小结", on=date(2026, 12, 7))
        with pytest.raises(GrantInvalid):
            GrantSchedule("once", "09:00", 1, "催老周交稿", on=date(2026, 12, 7))
        for kind, day in (("weekly", 8), ("weekly", 0), ("monthly", 29)):
            with pytest.raises(GrantInvalid):
                GrantSchedule(cast("Any", kind), "09:00", day, "小结")
        for bad_at, brief in (("9:00", "小结"), ("24:00", "小结"), ("09:00", ""),
                              ("09:00", "字" * 201)):
            with pytest.raises(GrantInvalid):
                GrantSchedule("weekly", bad_at, 1, brief)
        late = GrantSchedule("once", "09:00", 0, "催老周交稿", on=date(2026, 12, 20))
        with pytest.raises(GrantInvalid):
            await self.api.propose(BUTLER, draft_for(until=at(10, 2), schedule=late))
        ok = GrantSchedule("once", "09:00", 0, "催老周交稿", on=date(2026, 12, 10))
        g = await self.api.propose(BUTLER, draft_for(until=at(10, 2), schedule=ok))
        assert g.scope.schedule == ok

    # ---- 命中 ----

    async def test_match_counterparty_contact(self) -> None:
        """对方要满足对象规则、效应与命令要对上；每个对方都要被认。"""
        g = await self._active(draft_for(ZHOU))
        m = await self.lookup.match(req(), now=T0)
        assert m is not None and m.grant_id == g.id and m.version is not None
        assert m.summary == g.summary
        assert await self.lookup.match(req(cp=("fake.contact:2",)), now=T0) is None
        assert await self.lookup.match(req(cp=(ZHOU, "fake.contact:2")), now=T0) is None
        assert await self.lookup.match(req(OUTWARD), now=T0) is None
        assert await self.lookup.match(req(action="outbound.send_mail"), now=T0) is None
        assert await self.lookup.match(req(cp=()), now=T0) is None

    async def test_match_relation_rule_via_memory(self) -> None:
        """``relation`` 规则：对方与主人之间有这条关系，且出处是主人说的或已核实。"""
        await self.memory.add_entity(
            A, Entity("ent_zhou", "person", "老周", (), OWNER_LABEL))
        said = await self.memory.record(A, AssertionDraft(
            "ent_zhou", "rel.colleague", "ent_self", "owner_said", "owner", None, OWNER_LABEL))
        rule = CounterpartyRule("relation", "rel.colleague", "同事")
        g = await self._active(draft_for(rules=(rule,)))
        m = await self.lookup.match(req(cp=("ent_zhou",)), now=T0)
        assert m is not None and m.grant_id == g.id
        assert await self.lookup.match(req(cp=("fake.contact:9",)), now=T0) is None
        await self.memory.forget(A, said.id)
        await self.memory.record(A, AssertionDraft(
            "ent_zhou", "rel.colleague", "ent_self", "pending", "owner", None, OWNER_LABEL))
        assert await self.lookup.match(req(cp=("ent_zhou",)), now=T0) is None

    async def test_no_conflict_condition(self) -> None:
        """``no_conflict``：窗口里有忙的日程就不成立；被回应的邀请自己与空闲的不算；没窗口不成立。"""
        cond = GrantCondition("no_conflict", {})
        await self._active(draft_for(conditions=(cond,)))
        window = (at(2, 6), at(2, 7))
        assert await self.lookup.match(req(window=window), now=T0) is not None
        ev = await self.agenda.create_event(A, "撞的会", at(2, 6, 30), at(2, 7, 30))
        assert await self.lookup.match(req(window=window), now=T0) is None
        assert await self.lookup.match(req(window=window, answers=ev.id), now=T0) is not None
        assert await self.lookup.match(req(window=None), now=T0) is None
        await self.agenda.update_event(A, ev.id, start=at(3, 6), end=at(3, 7))
        await self.agenda.create_event(
            A, "空闲", at(2, 6, 30), at(2, 7, 30), busy=False)
        assert await self.lookup.match(req(window=window), now=T0) is not None

    async def test_working_hours_condition_owner_timezone(self) -> None:
        """``working_hours`` 按主人时区判窗口起止都在工作时间里。"""
        cond = GrantCondition("working_hours", {"start": "09:00", "end": "18:00",
                                                "weekdays": "1-5"})
        await self._active(draft_for(conditions=(cond,)))
        assert await self.lookup.match(req(window=(at(1, 1, 30), at(1, 2, 30))), now=T0)
        assert await self.lookup.match(req(window=(at(1, 10, 30), at(1, 11, 30))),
                                       now=T0) is None
        assert await self.lookup.match(req(window=(at(5, 2), at(5, 3))), now=T0) is None
        assert await self.lookup.match(req(window=None), now=T0) is None

    async def test_max_per_week_counts_uses(self) -> None:
        """``max_per_week``：本周（主人时区、周一起）用满就不命中，下周又命中。"""
        cond = GrantCondition("max_per_week", {"n": "1"})
        await self._active(draft_for(conditions=(cond,)))
        m = await self.lookup.match(req(), now=T0)
        assert m is not None and await self._use(m)
        assert await self.lookup.match(req(), now=T0) is None
        assert await self.lookup.match(req(), now=at(6, 15, 59)) is None
        self.now = at(6, 16)  # 上海 12-07 周一 00:00
        assert await self.lookup.match(req(), now=self.now) is not None

    async def test_revoked_or_expired_never_match(self) -> None:
        """收回后立即不命中；到期后不命中、不在 ``active`` 里、读出是 expired。"""
        g = await self._active(draft_for())
        assert await self.lookup.match(req(), now=T0) is not None
        revoked = await self.api.revoke(A, g.id)
        assert revoked.state == "revoked" and revoked.revoked_at == T0
        assert await self.lookup.match(req(), now=T0) is None
        short = await self._active(draft_for(until=T0 + timedelta(hours=1)))
        assert await self.lookup.match(req(), now=T0) is not None
        self.now = T0 + timedelta(hours=2)
        assert await self.lookup.match(req(), now=self.now) is None
        assert await self.api.active(A) == []
        got = await self.api.get(A, short.id)
        assert got is not None and got.state == "expired"

    async def test_state_conflicts(self) -> None:
        """确认已收回的、收回已到期的、延期已收回的都冲突；不认识的授权号抛 ``GrantNotFound``。"""
        g = await self._active(draft_for(until=T0 + timedelta(hours=1)))
        other = await self._active(draft_for())
        await self.api.revoke(A, other.id)
        with pytest.raises(GrantStateConflict):
            await self.api.confirm(A, other.id)
        with pytest.raises(GrantStateConflict):
            await self.api.revoke(A, other.id)
        with pytest.raises(GrantStateConflict):
            await self.api.extend(A, other.id, T0 + timedelta(days=60))
        self.now = T0 + timedelta(hours=2)
        with pytest.raises(GrantStateConflict):
            await self.api.revoke(A, g.id)
        for call in (self.api.confirm(A, "grt_missing"), self.api.revoke(A, "grt_missing"),
                     self.api.uses(A, "grt_missing")):
            with pytest.raises(GrantNotFound):
                await call

    async def test_covers_counterparty_only(self) -> None:
        """开工前评审 R4：``covers`` 只看对象规则、不看条件。"""
        cond = GrantCondition("no_conflict", {})
        g = await self._active(draft_for(conditions=(cond,)))
        await self.agenda.create_event(A, "撞的会", at(2, 6, 30), at(2, 7, 30))
        assert await self.api.covers(A, action=RESPOND, counterparty_id=ZHOU, now=T0) is True
        assert await self.lookup.match(req(window=(at(2, 6), at(2, 7))), now=T0) is None
        assert await self.api.covers(A, action=RESPOND, counterparty_id="fake.contact:9",
                                     now=T0) is False
        assert await self.api.covers(A, action="outbound.send_mail", counterparty_id=ZHOU,
                                     now=T0) is False
        assert await self.api.covers(B, action=RESPOND, counterparty_id=ZHOU, now=T0) is False
        await self.api.revoke(A, g.id)
        assert await self.api.covers(A, action=RESPOND, counterparty_id=ZHOU, now=T0) is False

    # ---- 用到 ----

    async def test_mark_used_after_revoke_returns_false(self) -> None:
        """命中之后、记用到之前被收回：交回假，不记用到。"""
        g = await self._active(draft_for())
        m = await self.lookup.match(req(), now=T0)
        assert m is not None
        await self.api.revoke(A, g.id)
        assert await self._use(m) is False
        assert await self.api.uses(A, g.id) == []

    async def test_mark_used_enforces_max_per_week_under_race(self) -> None:
        """两个并发 ``mark_used`` 拿着同一个版本、``n=1``：恰好一个成功。"""
        cond = GrantCondition("max_per_week", {"n": "1"})
        g = await self._active(draft_for(conditions=(cond,)))
        m1 = await self.lookup.match(req(), now=T0)
        m2 = await self.lookup.match(req(), now=T0)
        assert m1 is not None and m2 is not None and m1.version == m2.version
        results = await asyncio.gather(self._use(m1, "dec_1"), self._use(m2, "dec_2"))
        assert sorted(results) == [False, True]
        assert len(await self.api.uses(A, g.id)) == 1

    async def test_uses_lists_decisions(self) -> None:
        """``uses`` 列出每次用到，新的在前。"""
        g = await self._active(draft_for())
        m = await self.lookup.match(req(), now=T0)
        assert m is not None and await self._use(m, "dec_1")
        assert await self.api.uses(A, g.id) == [GrantUse(T0, "dec_1", RESPOND, (ZHOU,))]
        self.now = T0 + timedelta(minutes=5)
        m = await self.lookup.match(req(), now=self.now)
        assert m is not None and await self._use(m, "dec_2")
        assert [u.decision_id for u in await self.api.uses(A, g.id)] == ["dec_2", "dec_1"]
        assert [u.decision_id for u in await self.api.uses(A, g.id, limit=1)] == ["dec_2"]

    async def test_earliest_created_wins(self) -> None:
        """几条都命中取最早建的（不论哪条先确认）。"""
        first = await self.api.propose(BUTLER, draft_for(summary="先建的"))
        self.now = T0 + timedelta(seconds=1)
        second = await self._active(draft_for(summary="后建的"))
        await self.api.confirm(A, first.id)
        m = await self.lookup.match(req(), now=self.now)
        assert m is not None and m.grant_id == first.id and m.grant_id != second.id

    async def test_isolation_between_owners(self) -> None:
        """B 看不到、用不上 A 的授权。"""
        g = await self._active(draft_for())
        assert await self.api.get(B, g.id) is None
        assert await self.api.active(B) == []
        b_butler = scope_for("own_b", Actor("butler", "butler"))
        assert await self.lookup.match(req(scope=b_butler), now=T0) is None
        with pytest.raises(GrantNotFound):
            await self.api.revoke(B, g.id)
        assert await self.api.get(A, g.id) == g
