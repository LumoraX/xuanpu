"""闸门的契约测试（规范第 7.1 节判定表 R0–R9）：假实现与 L6 的真实现都要过同一套。

用法：继承 ``GateContract``，实现 ``make_gate(budget)``（用给定的用量预算造一个新闸门）。
判定表按「R0 到 R9 取第一条命中的」逐行写；第一版没有 ``confirm``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.gate.ports import (
    DecisionNotFound,
    EffectClass,
    GateRequest,
    Origin,
)
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.gate.ports import Change, Gate, Protected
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
