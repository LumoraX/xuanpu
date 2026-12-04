"""闸门的契约测试（规范第 7.1 节判定表 R0–R9；第二版 R10–R13 见 W3-0 契约稿第 3.2、11.1 节）。

用法：继承 ``GateContract``，实现 ``make_gate(budget)``（用给定的用量预算造一个新闸门）。
判定表按「R0 到 R9 取第一条命中的」逐行写；第一版没有 ``confirm``。

第二版：继承 ``GateV2Contract``，实现 ``make_gate(budget, *, grants, silence, clock, seal_key)``、
``view``、``grant_used``；假闸门 ``TableGate(table="v2")`` 与真闸门 ``GovernedGate(table="v2")``
都要过（开工前收口 C20、开工前评审 R3）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.errors import ConflictError, PermissionDeniedError
from server.kernel.gate.policy import (
    R0_REASON,
    R1_REASON,
    R2_REASON,
    R3_REASON,
    R4_REASON,
    R7_NO_PURPOSE,
    R8_REASON,
    R9_REASON,
    PolicyContext,
    judge,
)
from server.kernel.gate.ports import (
    Counterparty,
    DecisionNotFound,
    DecisionNotWaiting,
    EffectClass,
    GateFacts,
    GateRequest,
    GrantMatch,
    Origin,
    SilenceNotDue,
    SilencePlan,
)
from server.kernel.gate.seal import SealKey
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.gate_v2 import FakeGrants, FakeSilence
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.gate.ports import (
        Change,
        Gate,
        GateDecision,
        GrantLookup,
        Protected,
        SilenceIntent,
        SilencePlanner,
    )
    from server.kernel.models.ports import BudgetState, UsageBudget
    from server.kernel.scope import Label, Scope

A = scope_for("own_a")
B = scope_for("own_b")

def req(effect: Any, *, target: str | None = None,
        labels: tuple[Label, ...] = (OWNER_LABEL,), origin: Origin = Origin.OWNER_SAID,
        change: Change = "create", touches: frozenset[Protected] = frozenset(),
        purpose: UsagePurpose | None = None, key: str | None = None,
        scope: Scope = A) -> GateRequest:
    """造一条闸门请求；缺省是主人本人在自己地盘里新建。"""
    return GateRequest(scope=scope, effect=effect, action="test.act", target=target,
                       input_labels=labels, origin=origin, summary="测试动作", change=change,
                       touches=touches, purpose=purpose, idempotency_key=key)


# 判定表逐行：（规则、效应、目标、标签、来源、变更、受保护对象、用途、预算状态、判定）
TABLE = [
    ("R1", EffectClass.OWNER_DOMAIN, None, (EXTERNAL_LABEL,), Origin.BUTLER_DRAFTED, "modify",
     frozenset(), None, "normal", "deny"),
    ("R1", EffectClass.OWNER_DOMAIN, None, (EXTERNAL_LABEL,), Origin.BUTLER_DRAFTED, "delete",
     frozenset(), None, "normal", "deny"),
    ("R1", EffectClass.OWNER_DOMAIN, None, (EXTERNAL_LABEL,), Origin.BUTLER_DRAFTED, "create",
     frozenset({"soul"}), None, "normal", "deny"),
    ("R1", EffectClass.READ_EXTERNAL, None, (OWNER_LABEL, EXTERNAL_LABEL), Origin.OWNER_SAID,
     "modify", frozenset(), None, "normal", "deny"),
    ("R2", EffectClass.OUTWARD, "self", (OWNER_LABEL,), Origin.EXTERNAL_DERIVED, "create",
     frozenset(), None, "normal", "deny"),
    ("R2", EffectClass.MODEL_CALL, None, (OWNER_LABEL,), Origin.EXTERNAL_DERIVED, "none",
     frozenset(), UsagePurpose.OWNER_TASK, "normal", "deny"),
    ("R3", EffectClass.OWNER_DOMAIN, None, (OWNER_LABEL,), Origin.OWNER_SAID, "delete",
     frozenset(), None, "normal", "allow"),
    ("R3", EffectClass.OWNER_DOMAIN, None, (EXTERNAL_LABEL,), Origin.EXTERNAL_DERIVED, "create",
     frozenset(), None, "normal", "allow"),
    ("R3", EffectClass.OWNER_DOMAIN, None, (OWNER_LABEL,), Origin.OWNER_SAID, "modify",
     frozenset({"setting"}), None, "normal", "allow"),
    ("R4", EffectClass.OUTWARD, "self", (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "create",
     frozenset(), None, "normal", "allow"),
    ("R5", EffectClass.OUTWARD, "zhang@example.com", (OWNER_LABEL,), Origin.OWNER_SAID, "create",
     frozenset(), None, "normal", "deny"),
    ("R5", EffectClass.OUTWARD, None, (OWNER_LABEL,), Origin.OWNER_SAID, "create",
     frozenset(), None, "normal", "deny"),
    ("R6", EffectClass.MONEY, None, (OWNER_LABEL,), Origin.OWNER_SAID, "create",
     frozenset(), None, "normal", "deny"),
    ("R6", EffectClass.APPROVAL, None, (OWNER_LABEL,), Origin.OWNER_SAID, "create",
     frozenset(), None, "normal", "deny"),
    ("R6", EffectClass.COMMITMENT, None, (OWNER_LABEL,), Origin.OWNER_SAID, "create",
     frozenset(), None, "normal", "deny"),
    ("R7", EffectClass.MODEL_CALL, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none",
     frozenset(), UsagePurpose.PROACTIVE, "near_cap", "deny"),
    ("R7", EffectClass.SEARCH, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none",
     frozenset(), UsagePurpose.VERIFICATION, "over_cap", "deny"),
    ("R7", EffectClass.MODEL_CALL, None, (OWNER_LABEL,), Origin.OWNER_SAID, "none",
     frozenset(), UsagePurpose.OWNER_TASK, "over_cap", "allow"),
    ("R7", EffectClass.MODEL_CALL, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none",
     frozenset(), UsagePurpose.PROACTIVE, "normal", "allow"),
    ("R7", EffectClass.SEARCH, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none",
     frozenset(), UsagePurpose.ARTISAN, "near_cap", "allow"),
    ("R7", EffectClass.MODEL_CALL, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none",
     frozenset(), None, "normal", "deny"),
    ("R8", EffectClass.READ_EXTERNAL, None, (OWNER_LABEL,), Origin.BUTLER_DRAFTED, "none",
     frozenset(), None, "normal", "allow"),
    ("R8", EffectClass.READ_EXTERNAL, None, (EXTERNAL_LABEL,), Origin.EXTERNAL_DERIVED, "none",
     frozenset(), None, "normal", "allow"),
]


class GateContract:
    """闸门契约：子类实现 ``make_gate``。"""

    def make_gate(self, budget: UsageBudget) -> Gate:
        """用给定的用量预算造一个新闸门。"""
        raise NotImplementedError

    @pytest.fixture
    def gate_factory(self) -> Callable[[BudgetState], Gate]:
        """按预算状态造闸门。"""
        return lambda state: self.make_gate(FakeBudget(state))

    @pytest.fixture
    def gate(self, gate_factory: Callable[[BudgetState], Gate]) -> Gate:
        """预算正常的闸门。"""
        return gate_factory("normal")

    @pytest.mark.parametrize(
        ("rule", "effect", "target", "labels", "origin", "change", "touches", "purpose",
         "budget", "verdict"), TABLE)
    async def test_v1_gate_table(self, gate_factory: Callable[[BudgetState], Gate], rule: str,
                                 effect: EffectClass, target: str | None,
                                 labels: tuple[Label, ...], origin: Origin, change: Change,
                                 touches: frozenset[Protected], purpose: UsagePurpose | None,
                                 budget: BudgetState, verdict: str) -> None:
        """判定表逐行：结论对，理由不空，判定号不空。"""
        gate = gate_factory(budget)
        decision = await gate.decide(req(effect, target=target, labels=labels, origin=origin,
                                         change=change, touches=touches, purpose=purpose))
        assert decision.verdict == verdict, rule
        assert decision.reason
        assert decision.decision_id

    async def test_r7_reason_comes_from_budget(self) -> None:
        """R7 不放行时理由取预算的。"""
        budget = FakeBudget("near_cap")
        gate = self.make_gate(budget)
        decision = await gate.decide(req(EffectClass.MODEL_CALL, change="none",
                                         purpose=UsagePurpose.PROACTIVE))
        assert decision.verdict == "deny"
        assert decision.reason == (await budget.admit(A, UsagePurpose.PROACTIVE)).reason

    async def test_r0_blocks_repeat_after_unknown_outcome(self, gate: Gate) -> None:
        """上一次结果不明：同一 idempotency_key 再判定一律 deny，主人拍板之后才放行。"""
        first = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k1"))
        assert first.verdict == "allow"
        await gate.record(A, first.decision_id, outcome="unknown", receipt_ref=None)
        again = await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k1"))
        assert again.verdict == "deny"
        assert "不清楚" in again.reason
        # 别的 key、别的主人同一个 key 不受影响
        assert (await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k2"))).verdict == "allow"
        assert (await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k1", scope=B))).verdict \
            == "allow"
        await gate.resolve(A, first.decision_id, approved=True)
        assert (await gate.decide(req(EffectClass.OWNER_DOMAIN, key="k1"))).verdict == "allow"

    async def test_r0_precedes_other_rules(self, gate: Gate) -> None:
        """R0 排在最前：结果不明之后，本来会放行的读外部也被拦下。"""
        first = await gate.decide(req(EffectClass.READ_EXTERNAL, change="none", key="read-1"))
        await gate.record(A, first.decision_id, outcome="unknown", receipt_ref=None)
        again = await gate.decide(req(EffectClass.READ_EXTERNAL, change="none", key="read-1"))
        assert again.verdict == "deny"

    async def test_done_or_failed_outcome_does_not_block(self, gate: Gate) -> None:
        """结果明确（做完或失败）不触发 R0。"""
        for outcome, key in (("done", "d"), ("failed", "f")):
            first = await gate.decide(req(EffectClass.OWNER_DOMAIN, key=key))
            await gate.record(A, first.decision_id, outcome=outcome,  # type: ignore[arg-type]
                              receipt_ref="r-1")
            assert (await gate.decide(req(EffectClass.OWNER_DOMAIN, key=key))).verdict \
                == "allow"

    async def test_r9_unknown_effect_denied(self, gate: Gate) -> None:
        """闸门不认识的效应类别一律 deny。"""
        decision = await gate.decide(req("teleport"))
        assert decision.verdict == "deny"
        assert decision.reason

    async def test_outward_deny_reason_mentions_draft(self, gate: Gate) -> None:
        """对外发给别人：理由说邀请已拟好、请主人自己发。"""
        decision = await gate.decide(req(EffectClass.OUTWARD, target="zhang@example.com"))
        assert "邀请已拟好" in decision.reason

    async def test_record_unknown_decision_raises(self, gate: Gate) -> None:
        """记一个不存在（或别的主人）的判定号抛 ``DecisionNotFound``。"""
        with pytest.raises(DecisionNotFound):
            await gate.record(A, "dec_missing", outcome="done", receipt_ref=None)
        mine = await gate.decide(req(EffectClass.OWNER_DOMAIN))
        with pytest.raises(DecisionNotFound):
            await gate.record(B, mine.decision_id, outcome="done", receipt_ref=None)
        with pytest.raises(DecisionNotFound):
            await gate.resolve(B, mine.decision_id, approved=False)

    async def test_decision_ids_unique(self, gate: Gate) -> None:
        """每次判定都给新的判定号。"""
        ids = {(await gate.decide(req(EffectClass.OWNER_DOMAIN))).decision_id for _ in range(5)}
        assert len(ids) == 5


# ---- 第二版判定表（W3-0 契约稿第 3.2、11.1 节） ----
# 第二版的用例写成 ``GateV2Contract``：钩子与 ``GateContract`` 同名不同形（多了授权、久不回、时钟、
# 钥匙），所以两者不混进同一个 ``Test*`` 类。``settle``、``withdraw`` 的用例随协议在 W3-0b Task 5 加
# （契约稿第 3.5 节）。

T0 = datetime(2026, 12, 1, 2, 0, tzinfo=UTC)
"""第二版用例的「现在」：上海 10:00。"""

BUTLER = Actor("butler", "butler")
ARTISAN = Actor("artisan", "art_1")
CONTACT = "fake.contact:1"
FACTS = GateFacts(counterparty=(Counterparty(CONTACT, "老张"),), content=("老张，我晚十分钟到",),
                  channel="message")
GRANT = GrantMatch("grt_1", "老周约的会", 1)
PLAN = SilencePlan(wait_until=T0 + timedelta(hours=24), remind_at=T0 + timedelta(hours=22))
CLEAN: tuple[Label, ...] = (OWNER_LABEL,)
TAINTED: tuple[Label, ...] = (OWNER_LABEL, EXTERNAL_LABEL)

# 第二版新理由：契约稿第 3.2 节表的原文，逐字
R10_TEXT = "你亲口说了发什么、发给谁"
R12_TEXT = "要先给你看过再办"
R12_TAINTED_TEXT = "这件事碰过外面读来的内容，要你看过再办"
R13_TEXT = "付款与组织审批还没有，这件事不能办"

BUTLER_A = scope_for("own_a", BUTLER)
"""主人 A 名下以管家为执行者的作用域：``settle``、``withdraw`` 由管家调（开工前收口 C28）。"""
SETTLE_REASON = "到点了，按说好的发"


def oc(effect: Any = EffectClass.OUTWARD, *, actor: Actor | None = BUTLER,
       target: str | None = CONTACT, labels: tuple[Label, ...] = CLEAN,
       origin: Origin = Origin.BUTLER_DRAFTED, change: Change = "create",
       facts: GateFacts | None = FACTS, evidence_ref: str | None = None,
       on_silence: SilenceIntent | None = None, purpose: UsagePurpose | None = None,
       key: str | None = None, owner: str = "own_a") -> GateRequest:
    """造一条第二版请求；缺省是管家拟的、给老张（``fake.contact:1``）发一条消息。

    ``actor=None`` 是主人本人。
    """
    return GateRequest(scope=scope_for(owner, actor), effect=effect, action="outbound.send",
                       target=target, input_labels=labels, origin=origin,
                       summary="给老张发消息", change=change, purpose=purpose,
                       idempotency_key=key, facts=facts, evidence_ref=evidence_ref,
                       on_silence=on_silence)


def sealed(key: SealKey, request: GateRequest) -> GateRequest:
    """像命令总线那样，在请求拼齐之后最后一步盖戳。"""
    return replace(request, owner_seal=key.seal(request))


def said(key: SealKey, **kw: Any) -> GateRequest:
    """管家声称主人说的、带主人那条消息的 id、用 ``key`` 盖了戳的请求。"""
    return sealed(key, oc(origin=Origin.OWNER_SAID, evidence_ref="msg_1", **kw))


@dataclass(frozen=True)
class Expect:
    """一行判定表的期望：结论、理由（逐字）、依据、授权号、等到几点。"""

    verdict: str
    reason: str
    basis: str | None = None
    grant_id: str | None = None
    wait_until: datetime | None = None


@dataclass(frozen=True)
class DecisionView:
    """契约测试看判定的统一视图（开工前收口 C20、C34）：真假闸门各自从留痕里取。

    Attributes:
        verdict: 判定结论。
        basis: 放行依据。
        grant_id: 用到的授权号。
        wait_until: 久不回时等到几点。
        waiting: 还在等主人定（``confirm`` 且没有结论）。
        resolution: 结论（``approved``、``rejected``……）；没有为 None。
    """

    verdict: str
    basis: str | None
    grant_id: str | None
    wait_until: datetime | None
    waiting: bool
    resolution: str | None


# 判定表逐行（R0 另写：要先记一次结果不明）：行 → （请求，授权命中，久不回规划，期望）
Row = tuple[GateRequest, GrantMatch | None, SilencePlan | None, Expect]


def _v2_row(case: str, key: SealKey) -> Row:
    """第二版判定表的一行；R10 行用 ``key`` 盖戳（开工前评审 R3）。"""
    rows: dict[str, Row] = {
        "R1": (oc(labels=TAINTED, change="modify"), GRANT, None, Expect("deny", R1_REASON)),
        "R2": (oc(origin=Origin.EXTERNAL_DERIVED), GRANT, None, Expect("deny", R2_REASON)),
        "R3": (oc(EffectClass.OWNER_DOMAIN, target=None, facts=None), None, None,
               Expect("allow", R3_REASON)),
        "R4": (oc(target="self"), None, None, Expect("allow", R4_REASON)),
        "R7": (oc(EffectClass.MODEL_CALL, target=None, change="none", facts=None), None, None,
               Expect("deny", R7_NO_PURPOSE)),
        "R8": (oc(EffectClass.READ_EXTERNAL, target=None, change="none", facts=None), None,
               None, Expect("allow", R8_REASON)),
        "R9": (oc("teleport", facts=None), None, None, Expect("deny", R9_REASON)),
        "R10": (said(key), None, None, Expect("allow", R10_TEXT, "owner_said")),
        "R11": (oc(), GRANT, None, Expect("allow", "按你给的长期授权：老周约的会", "grant",
                                          "grt_1")),
        "R12": (oc(), None, PLAN, Expect("confirm", R12_TEXT)),
        "R12_wait": (oc(on_silence="do"), None, PLAN,
                     Expect("confirm", R12_TEXT, wait_until=T0 + timedelta(hours=24))),
        "R12_tainted": (oc(labels=TAINTED, on_silence="do"), None, PLAN,
                        Expect("confirm", R12_TAINTED_TEXT)),
        "R13": (oc(EffectClass.MONEY), GRANT, None, Expect("deny", R13_TEXT)),
    }
    return rows[case]


def assert_decision(decision: GateDecision, expect: Expect) -> None:
    """判定的五项逐一对上期望。"""
    assert (decision.verdict, decision.reason) == (expect.verdict, expect.reason)
    assert (decision.basis, decision.grant_id, decision.wait_until) == (
        expect.basis, expect.grant_id, expect.wait_until)
    assert decision.decision_id


class GateV2Contract:
    """第二版闸门契约：子类实现 ``make_gate``、``view``、``grant_used``（开工前收口 C20）。

    套件每例造一把 ``SealKey`` 交给 ``make_gate``，管家的 R10 请求由套件用它盖戳（开工前评审 R3）。
    授权与久不回用脚本化的 ``FakeGrants``、``FakeSilence``，时钟停在 ``T0``。
    """

    def make_gate(self, budget: UsageBudget, *, grants: GrantLookup | None,
                  silence: SilencePlanner | None, clock: FakeClock, seal_key: SealKey) -> Gate:
        """造一个开着第二版判定表的闸门。"""
        raise NotImplementedError

    async def view(self, gate: Gate, scope: Scope, decision_id: str) -> DecisionView:
        """读一次判定的统一视图。"""
        raise NotImplementedError

    async def grant_used(self, gate: Gate, scope: Scope) -> list[str]:
        """这位主人名下记过「用到了长期授权」的判定号，按先后。"""
        raise NotImplementedError

    @pytest.fixture
    def seal_key(self) -> SealKey:
        """每例一把新钥匙，只交给闸门与套件（套件扮演命令总线盖戳）。"""
        return SealKey()

    def gate_with(self, seal_key: SealKey, *, grants: FakeGrants | None = None,
                  silence: FakeSilence | None = None, budget: UsageBudget | None = None) -> Gate:
        """用脚本化的授权与久不回造闸门；不给就是什么都不命中的。"""
        return self.make_gate(budget or FakeBudget(), grants=grants or FakeGrants(),
                              silence=silence or FakeSilence(), clock=FakeClock(T0),
                              seal_key=seal_key)

    async def _decide_r0(self, seal_key: SealKey) -> GateDecision:
        """R0：同一 key 上一次结果不明，再判就拒。"""
        gate = self.gate_with(seal_key)
        first = await gate.decide(oc(EffectClass.OWNER_DOMAIN, target=None, facts=None, key="k1"))
        assert first.verdict == "allow"
        await gate.record(A, first.decision_id, outcome="unknown", receipt_ref=None)
        return await gate.decide(oc(EffectClass.OWNER_DOMAIN, target=None, facts=None,
                                    key="k1"))

    @pytest.mark.parametrize("case", ["R0", "R1", "R2", "R3", "R4", "R7", "R8", "R9", "R10",
                                      "R11", "R12", "R12_wait", "R12_tainted", "R13"])
    async def test_v2_table(self, seal_key: SealKey, case: str) -> None:
        """判定表逐行：结论、理由（逐字）、依据、授权号、等到几点都对。"""
        if case == "R0":
            assert_decision(await self._decide_r0(seal_key), Expect("deny", R0_REASON))
            return
        request, match, plan, expect = _v2_row(case, seal_key)
        gate = self.gate_with(seal_key, grants=FakeGrants(match), silence=FakeSilence(plan))
        assert_decision(await gate.decide(request), expect)

    async def test_r10_requires_bus_vouch(self, seal_key: SealKey) -> None:
        """R10 不信调用方：非主人本人只有执行者是管家、戳由同一把钥匙对这份请求算出才放行。"""
        gate = self.gate_with(seal_key)
        unsealed = oc(origin=Origin.OWNER_SAID, evidence_ref="msg_1")
        demoted = Expect("confirm", R12_TEXT)
        # 没盖戳
        assert_decision(await gate.decide(unsealed), demoted)
        # 另一把钥匙盖的
        assert_decision(await gate.decide(sealed(SealKey(), unsealed)), demoted)
        # 给请求 A 盖的戳原样挪到只改了 facts.content 的请求 B
        stamp = seal_key.seal(unsealed)
        moved = replace(unsealed, facts=replace(FACTS, content=("老张，我晚一小时到",)),
                        owner_seal=stamp)
        assert_decision(await gate.decide(moved), demoted)
        # 执行者是匠人，同一把钥匙盖了戳
        assert_decision(await gate.decide(said(seal_key, actor=ARTISAN)), demoted)
        # 正确盖戳的管家请求
        assert_decision(await gate.decide(said(seal_key)), Expect("allow", R10_TEXT, "owner_said"))
        # 主人本人不盖戳
        owner = oc(actor=None, origin=Origin.OWNER_SAID)
        assert_decision(await gate.decide(owner), Expect("allow", R10_TEXT, "owner_said"))

    async def test_new_reasons_exact(self, seal_key: SealKey) -> None:
        """第二版五句理由逐字等于契约稿第 3.2 节表。"""
        gate = self.gate_with(seal_key)
        assert (await gate.decide(said(seal_key))).reason == "你亲口说了发什么、发给谁"
        granted = self.gate_with(seal_key, grants=FakeGrants(GRANT))
        assert (await granted.decide(oc())).reason == "按你给的长期授权：老周约的会"
        assert (await gate.decide(oc())).reason == "要先给你看过再办"
        assert (await gate.decide(oc(labels=TAINTED))).reason \
            == "这件事碰过外面读来的内容，要你看过再办"
        for effect in (EffectClass.MONEY, EffectClass.APPROVAL):
            assert (await gate.decide(oc(effect))).reason == "付款与组织审批还没有，这件事不能办"

    async def test_r12_wait_records_wait_until(self, seal_key: SealKey) -> None:
        """能等：判定与留痕都带上久不回规划给的 ``wait_until``，判定当下仍是 confirm。"""
        silence = FakeSilence(PLAN)
        gate = self.gate_with(seal_key, silence=silence)
        request = oc(on_silence="do")
        decision = await gate.decide(request)
        assert_decision(decision, Expect("confirm", R12_TEXT,
                                         wait_until=T0 + timedelta(hours=24)))
        assert silence.calls == [request]
        view = await self.view(gate, A, decision.decision_id)
        assert (view.verdict, view.wait_until, view.waiting) == (
            "confirm", T0 + timedelta(hours=24), True)

    async def test_r1_beats_grant(self, seal_key: SealKey) -> None:
        """外来标签改已有的东西：有授权也是 R1，授权一次都不问。"""
        grants = FakeGrants(GRANT)
        gate = self.gate_with(seal_key, grants=grants)
        for request in (oc(labels=TAINTED, change="modify"),
                        oc(labels=TAINTED, change="delete"),
                        replace(oc(labels=TAINTED), touches=frozenset({"grant"}))):
            assert_decision(await gate.decide(request), Expect("deny", R1_REASON))
        assert grants.calls == []
        assert await self.grant_used(gate, A) == []

    async def test_r2_beats_owner_said_and_grant(self, seal_key: SealKey) -> None:
        """只由外来内容引出的对外：带主人原话的 id、盖了戳、有授权、能等，都是 R2。"""
        grants, silence = FakeGrants(GRANT), FakeSilence(PLAN)
        gate = self.gate_with(seal_key, grants=grants, silence=silence)
        request = sealed(seal_key, oc(origin=Origin.EXTERNAL_DERIVED, evidence_ref="msg_1",
                                      on_silence="do"))
        assert_decision(await gate.decide(request), Expect("deny", R2_REASON))
        commit = oc(EffectClass.COMMITMENT, origin=Origin.EXTERNAL_DERIVED, evidence_ref="msg_1")
        assert_decision(await gate.decide(commit), Expect("deny", R2_REASON))
        assert grants.calls == [] and silence.calls == []

    async def test_tainted_butler_never_r10_r11(self, seal_key: SealKey) -> None:
        """染了外来的管家请求：盖了戳、带原话、有授权、能等，都只落 R12，不给 wait_until。"""
        grants, silence = FakeGrants(GRANT), FakeSilence(PLAN)
        gate = self.gate_with(seal_key, grants=grants, silence=silence)
        for request in (said(seal_key, labels=TAINTED, on_silence="do"),
                        oc(labels=TAINTED, on_silence="do"),
                        oc(EffectClass.COMMITMENT, labels=TAINTED, on_silence="do")):
            decision = await gate.decide(request)
            assert_decision(decision, Expect("confirm", R12_TAINTED_TEXT))
            view = await self.view(gate, A, decision.decision_id)
            assert (view.basis, view.grant_id, view.wait_until, view.waiting) == (
                None, None, None, True)
        assert grants.calls == [] and silence.calls == []
        assert await self.grant_used(gate, A) == []

    async def test_carried_labels_make_tainted(self, seal_key: SealKey) -> None:
        """被发送的东西自带外来标签（``facts.carried_labels``）、本次标签干净：照样算 T。

        命令总线会把 ``carried_labels`` 并进 ``input_labels``；直接调闸门的路径不保证，闸门自己也看
        （裁定 N1-2）。盖了戳、有授权、能等，都只落 R12、不给 wait_until、不问授权与久不回。
        """
        grants, silence = FakeGrants(GRANT), FakeSilence(PLAN)
        gate = self.gate_with(seal_key, grants=grants, silence=silence)
        carried = replace(FACTS, carried_labels=(EXTERNAL_LABEL,))
        for request in (said(seal_key, facts=carried, on_silence="do"),
                        oc(facts=carried, on_silence="do")):
            assert request.input_labels == CLEAN
            assert_decision(await gate.decide(request), Expect("confirm", R12_TAINTED_TEXT))
        # 改已有的东西时同样是 R1
        assert_decision(await gate.decide(oc(facts=carried, change="modify")),
                        Expect("deny", R1_REASON))
        assert grants.calls == [] and silence.calls == []
        assert await self.grant_used(gate, A) == []

    async def test_owner_actor_r10_even_tainted(self, seal_key: SealKey) -> None:
        """主人本人亲手发：染了外来、没盖戳、没带消息 id 也是 R10。"""
        gate = self.gate_with(seal_key, grants=FakeGrants(GRANT))
        for request in (oc(actor=None, labels=TAINTED, origin=Origin.OWNER_SAID),
                        oc(actor=None, origin=Origin.OWNER_SAID,
                           facts=replace(FACTS, carried_labels=(EXTERNAL_LABEL,)))):
            decision = await gate.decide(request)
            assert_decision(decision, Expect("allow", R10_TEXT, "owner_said"))
        assert await self.grant_used(gate, A) == []

    async def test_butler_owner_said_without_evidence_is_r12(self, seal_key: SealKey) -> None:
        """管家声称主人说的、戳也对，但没带主人那条消息的 id：R12。"""
        gate = self.gate_with(seal_key)
        for ref in (None, ""):
            request = sealed(seal_key, oc(origin=Origin.OWNER_SAID, evidence_ref=ref))
            assert_decision(await gate.decide(request), Expect("confirm", R12_TEXT))

    async def test_r12_no_wait_until_when_tainted_or_answers_or_no_on_silence(
            self, seal_key: SealKey) -> None:
        """不能等的三种：染了外来；回应外来条目；管家没先说好到时怎么办。都不问久不回。"""
        cases = [(oc(labels=TAINTED, on_silence="do"), R12_TAINTED_TEXT),
                 (oc(facts=replace(FACTS, answers="inv_1"), on_silence="do"), R12_TEXT),
                 (oc(on_silence=None), R12_TEXT),
                 (oc(facts=None, on_silence="do"), R12_TEXT)]
        for request, reason in cases:
            silence = FakeSilence(PLAN)
            gate = self.gate_with(seal_key, silence=silence)
            decision = await gate.decide(request)
            assert_decision(decision, Expect("confirm", reason))
            assert (await self.view(gate, A, decision.decision_id)).wait_until is None
            assert silence.calls == []

    async def test_money_never_reaches_grant_lookup(self, seal_key: SealKey) -> None:
        """钱与审批在构造上授权不了：一律 R13，授权被问一次就失败。"""
        grants = FakeGrants(GRANT, raise_if_called=True)
        gate = self.gate_with(seal_key, grants=grants, silence=FakeSilence(PLAN))
        for effect in (EffectClass.MONEY, EffectClass.APPROVAL):
            for request in (oc(effect, on_silence="do"), said(seal_key, effect=effect),
                            oc(effect, actor=None, origin=Origin.OWNER_SAID)):
                assert_decision(await gate.decide(request), Expect("deny", R13_TEXT))
        assert grants.calls == []
        assert await self.grant_used(gate, A) == []

    async def test_grant_used_event_same_tx(self, seal_key: SealKey) -> None:
        """R11 放行时在写判定的同一事务里记一次用到；别的主人看不到。"""
        grants = FakeGrants(GRANT)
        gate = self.gate_with(seal_key, grants=grants)
        decision = await gate.decide(oc())
        assert_decision(decision, Expect("allow", "按你给的长期授权：老周约的会", "grant",
                                         "grt_1"))
        assert await self.grant_used(gate, A) == [decision.decision_id]
        assert await self.grant_used(gate, B) == []
        view = await self.view(gate, A, decision.decision_id)
        assert (view.verdict, view.basis, view.grant_id, view.waiting) == (
            "allow", "grant", "grt_1", False)

    async def test_mark_used_false_rejudges_to_r12_without_wait_until(
            self, seal_key: SealKey) -> None:
        """授权在判定与落库之间不再适用：重判落 R12，不给 wait_until，不记用到。"""
        grants, silence = FakeGrants(GRANT, mark_used=False), FakeSilence(PLAN)
        gate = self.gate_with(seal_key, grants=grants, silence=silence)
        decision = await gate.decide(oc(on_silence="do"))
        assert_decision(decision, Expect("confirm", R12_TEXT))
        assert len(grants.calls) == 1 and silence.calls == []
        assert await self.grant_used(gate, A) == []
        view = await self.view(gate, A, decision.decision_id)
        assert (view.basis, view.grant_id, view.wait_until, view.waiting) == (
            None, None, None, True)

    async def test_confirm_sets_waiting(self, seal_key: SealKey) -> None:
        """confirm 的判定在等主人定、还没有结论；放行与拒绝不在等。"""
        gate = self.gate_with(seal_key)
        waiting = await gate.decide(oc())
        view = await self.view(gate, A, waiting.decision_id)
        assert (view.verdict, view.waiting, view.resolution) == ("confirm", True, None)
        for request in (said(seal_key), oc(EffectClass.MONEY)):
            other = await self.view(gate, A, (await gate.decide(request)).decision_id)
            assert (other.waiting, other.resolution) == (False, None)

    async def test_v1_table_unchanged_when_table_v1(self, seal_key: SealKey) -> None:
        """第二版里「同第一版」的行（R0–R4、R7–R9）与第一版判定表逐字相同：结论与理由都一样。"""
        gate = self.gate_with(seal_key)
        for case in ("R1", "R2", "R3", "R4", "R7", "R8", "R9"):
            request, _, _, _ = _v2_row(case, seal_key)
            v1 = judge(request, PolicyContext(False, table="v1"))
            decision = await gate.decide(request)
            assert (decision.verdict, decision.reason) == (v1.verdict, v1.reason), case
        r0 = await self._decide_r0(seal_key)
        assert (r0.verdict, r0.reason) == ("deny", R0_REASON)

    # ---- 久不回的结论与收回（契约稿第 3.5 节，W3-0b Task 5） ----

    async def _waiting(self, seal_key: SealKey) -> tuple[Gate, FakeClock, str]:
        """造一件管家拟的、``wait_until = T0+24h`` 的 confirm：（闸门，时钟，判定号）。"""
        clock = FakeClock(T0)
        gate = self.make_gate(FakeBudget(), grants=FakeGrants(), silence=FakeSilence(PLAN),
                              clock=clock, seal_key=seal_key)
        decision = await gate.decide(oc(on_silence="do"))
        assert (decision.verdict, decision.wait_until) == ("confirm", T0 + timedelta(hours=24))
        return gate, clock, decision.decision_id

    async def test_settle_before_wait_until_raises(self, seal_key: SealKey) -> None:
        """没到 ``wait_until``：``SilenceNotDue``，判定仍在等。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(23 * 3600)
        with pytest.raises(SilenceNotDue):
            await gate.settle(BUTLER_A, decision_id, act=True, reason=SETTLE_REASON)
        assert (await self.view(gate, A, decision_id)).waiting

    async def test_settle_by_owner_denied(self, seal_key: SealKey) -> None:
        """主人本人不走 ``settle``（主人拍板走 ``resolve``）。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        with pytest.raises(PermissionDeniedError):
            await gate.settle(A, decision_id, act=True, reason=SETTLE_REASON)

    async def test_settle_act_sets_basis_silence_rule_and_allows_record(
            self, seal_key: SealKey) -> None:
        """到点按说好的办：依据 ``silence_rule``、结论 ``silence_act``，之后能记结果。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        await gate.settle(BUTLER_A, decision_id, act=True, reason=SETTLE_REASON)
        view = await self.view(gate, A, decision_id)
        assert (view.basis, view.resolution, view.waiting) == (
            "silence_rule", "silence_act", False)
        await gate.record(BUTLER_A, decision_id, outcome="done", receipt_ref=None)

    async def test_settle_twice_same_noop_opposite_conflict(self, seal_key: SealKey) -> None:
        """同样的结论再调是空操作；相反的结论抛 ``DecisionNotWaiting``。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        await gate.settle(BUTLER_A, decision_id, act=False, reason=SETTLE_REASON)
        await gate.settle(BUTLER_A, decision_id, act=False, reason=SETTLE_REASON)
        assert (await self.view(gate, A, decision_id)).resolution == "silence_skip"
        with pytest.raises(DecisionNotWaiting):
            await gate.settle(BUTLER_A, decision_id, act=True, reason=SETTLE_REASON)

    async def test_settle_refuses_tainted_answers_external(self, seal_key: SealKey) -> None:
        """染了外来、回复来函：判定不给 ``wait_until``，到点也 ``SilenceNotDue``；外来引出的 OC 是
        R2 拒绝，从没在等，``DecisionNotWaiting``（文档级的六种情形在真闸门自己的测试里逐一造）。"""
        clock = FakeClock(T0)
        gate = self.make_gate(FakeBudget(), grants=FakeGrants(), silence=FakeSilence(PLAN),
                              clock=clock, seal_key=seal_key)
        answers = replace(FACTS, answers="evt_1")
        held = [await gate.decide(oc(labels=TAINTED, on_silence="do")),
                await gate.decide(oc(facts=answers, on_silence="do"))]
        external = await gate.decide(oc(origin=Origin.EXTERNAL_DERIVED, on_silence="do"))
        await clock.advance(48 * 3600)
        for decision in held:
            assert (decision.verdict, decision.wait_until) == ("confirm", None)
            with pytest.raises(SilenceNotDue):
                await gate.settle(BUTLER_A, decision.decision_id, act=True,
                                  reason=SETTLE_REASON)
        with pytest.raises(DecisionNotWaiting):
            await gate.settle(BUTLER_A, external.decision_id, act=True, reason=SETTLE_REASON)

    async def test_withdraw_only_waiting(self, seal_key: SealKey) -> None:
        """只收回还在等的事；主人本人不收回（用 ``resolve(approved=False)``）。"""
        gate, _, decision_id = await self._waiting(seal_key)
        with pytest.raises(PermissionDeniedError):
            await gate.withdraw(A, decision_id, reason="拟稿删了")
        await gate.withdraw(BUTLER_A, decision_id, reason="拟稿删了")
        view = await self.view(gate, A, decision_id)
        assert (view.resolution, view.waiting) == ("withdrawn", False)
        with pytest.raises(DecisionNotWaiting):
            await gate.withdraw(BUTLER_A, decision_id, reason="拟稿删了")
        allowed = await gate.decide(said(seal_key))
        with pytest.raises(DecisionNotWaiting):
            await gate.withdraw(BUTLER_A, allowed.decision_id, reason="拟稿删了")

    async def test_resolve_approved_sets_basis_owner_said(self, seal_key: SealKey) -> None:
        """第二版主人批准：依据记 ``owner_said``；之后到点也不能再 ``settle``。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await gate.resolve(A, decision_id, approved=True)
        view = await self.view(gate, A, decision_id)
        assert (view.basis, view.resolution) == ("owner_said", "approved")
        await clock.advance(24 * 3600)
        with pytest.raises(DecisionNotWaiting):
            await gate.settle(BUTLER_A, decision_id, act=True, reason=SETTLE_REASON)

    async def test_settle_reason_length(self, seal_key: SealKey) -> None:
        """理由空、超 200 字、形似凭据：``ValueError``，不截断，判定仍在等。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        for reason in ("", "长" * 201, "sk-abcdefghijklmnopqrstuvwx"):
            with pytest.raises(ValueError):
                await gate.settle(BUTLER_A, decision_id, act=True, reason=reason)
        assert (await self.view(gate, A, decision_id)).waiting

    async def test_settle_unknown_decision_not_found(self, seal_key: SealKey) -> None:
        """B 拿 A 的判定号：``settle``、``withdraw`` 都 ``DecisionNotFound``。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        b_butler = scope_for("own_b", BUTLER)
        with pytest.raises(DecisionNotFound):
            await gate.settle(b_butler, decision_id, act=True, reason=SETTLE_REASON)
        with pytest.raises(DecisionNotFound):
            await gate.withdraw(b_butler, decision_id, reason="拟稿删了")
        with pytest.raises(DecisionNotFound):
            await gate.settle(BUTLER_A, "dec_missing", act=True, reason=SETTLE_REASON)

    # ---- 安全评审补的：收回与拍板的边界，真假闸门一致 ----

    async def test_withdraw_unknown_outcome_keeps_r0(self, seal_key: SealKey) -> None:
        """放行后结果不明：那一轮不能收回（收了 R0 就解除），同一请求再判仍是 R0 拒绝。"""
        gate = self.gate_with(seal_key)
        request = oc(EffectClass.OWNER_DOMAIN, target=None, facts=None, key="k1")
        first = await gate.decide(request)
        assert first.verdict == "allow"
        await gate.record(BUTLER_A, first.decision_id, outcome="unknown", receipt_ref=None)
        with pytest.raises(DecisionNotWaiting):
            await gate.withdraw(BUTLER_A, first.decision_id, reason="拟稿删了")
        again = await gate.decide(request)
        assert (again.verdict, again.reason) == ("deny", R0_REASON)

    async def test_unknown_after_silence_act_cannot_settle_or_withdraw(
            self, seal_key: SealKey) -> None:
        """按久不回办了、结果不明：转去等主人看，不能再 ``settle`` 重办，也不能 ``withdraw``。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        await gate.settle(BUTLER_A, decision_id, act=True, reason=SETTLE_REASON)
        await gate.record(BUTLER_A, decision_id, outcome="unknown", receipt_ref=None)
        for act in (True, False):
            with pytest.raises(DecisionNotWaiting):
                await gate.settle(BUTLER_A, decision_id, act=act, reason=SETTLE_REASON)
        with pytest.raises(DecisionNotWaiting):
            await gate.withdraw(BUTLER_A, decision_id, reason="拟稿删了")

    async def test_resolve_after_unknown_keeps_basis(self, seal_key: SealKey) -> None:
        """结果不明那一轮主人批准（看过了）：依据保留 ``silence_rule``，不改成 ``owner_said``。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        await gate.settle(BUTLER_A, decision_id, act=True, reason=SETTLE_REASON)
        await gate.record(BUTLER_A, decision_id, outcome="unknown", receipt_ref=None)
        await gate.resolve(A, decision_id, approved=True)
        view = await self.view(gate, A, decision_id)
        assert (view.basis, view.resolution) == ("silence_rule", "approved")

    async def test_resolve_by_non_owner_denied(self, seal_key: SealKey) -> None:
        """管家、匠人不能拍板：``PermissionDeniedError``，判定仍在等。"""
        gate, _, decision_id = await self._waiting(seal_key)
        for actor in (BUTLER, ARTISAN):
            with pytest.raises(PermissionDeniedError):
                await gate.resolve(scope_for("own_a", actor), decision_id, approved=True)
        assert (await self.view(gate, A, decision_id)).waiting

    async def test_resolve_opposite_conflict(self, seal_key: SealKey) -> None:
        """同样的拍板再来是空操作；反过来的拍板抛 ``ConflictError``，结论不变。"""
        gate, _, decision_id = await self._waiting(seal_key)
        await gate.resolve(A, decision_id, approved=True)
        await gate.resolve(A, decision_id, approved=True)
        with pytest.raises(ConflictError):
            await gate.resolve(A, decision_id, approved=False)
        assert (await self.view(gate, A, decision_id)).resolution == "approved"

    async def test_settle_withdraw_only_butler(self, seal_key: SealKey) -> None:
        """``settle``、``withdraw`` 只许管家调（开工前收口 C28）：匠人、系统、连接都 ``PermissionDeniedError``。"""
        gate, clock, decision_id = await self._waiting(seal_key)
        await clock.advance(24 * 3600)
        others = (ARTISAN, Actor("system", "governance.silence"), Actor("connection", "c_1"))
        for actor in others:
            scope = scope_for("own_a", actor)
            with pytest.raises(PermissionDeniedError):
                await gate.settle(scope, decision_id, act=True, reason=SETTLE_REASON)
            with pytest.raises(PermissionDeniedError):
                await gate.withdraw(scope, decision_id, reason="拟稿删了")
        assert (await self.view(gate, A, decision_id)).waiting
