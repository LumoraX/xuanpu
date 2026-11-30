"""判定表 R0–R9 纯函数的测试。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.gate.policy import (
    R0_REASON,
    R2_REASON,
    R6_REASON,
    PolicyContext,
    judge,
    needs_budget,
)
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.contracts.gate_suite import TABLE, A, req
from tests.fakes.models import FakeBudget

if TYPE_CHECKING:
    from server.kernel.gate.ports import Change, Protected
    from server.kernel.models.ports import BudgetState
    from server.kernel.scope import Label


@pytest.mark.parametrize(
    ("rule", "effect", "target", "labels", "origin", "change", "touches", "purpose",
     "state", "expected"), TABLE)
async def test_table_rows(rule: str, effect: EffectClass, target: str | None,
                          labels: tuple[Label, ...], origin: Origin, change: Change,
                          touches: frozenset[Protected], purpose: UsagePurpose | None,
                          state: BudgetState, expected: str) -> None:
    """判定表逐行：规则号与结论都对。"""
    budget = await FakeBudget(state).admit(A, purpose) if purpose is not None else None
    verdict = judge(req(effect, target=target, labels=labels, origin=origin, change=change,
                        touches=touches, purpose=purpose), PolicyContext(False, budget))
    assert verdict.rule == rule
    assert verdict.verdict == expected
    assert verdict.reason


def test_r0_first() -> None:
    """结果不明时 R0 排在最前。"""
    for effect in (EffectClass.READ_EXTERNAL, EffectClass.OWNER_DOMAIN):
        verdict = judge(req(effect), PolicyContext(pending_unknown=True))
        assert (verdict.rule, verdict.verdict, verdict.reason) == ("R0", "deny", R0_REASON)


def test_exact_reasons() -> None:
    """R2、R5、R6 的理由逐字。"""
    ctx = PolicyContext(False)
    r5 = judge(req(EffectClass.OUTWARD, target="zhang@example.com"), ctx)
    assert r5.reason == "第一版不替主人对外发送，邀请已拟好请主人自己发"
    for effect in (EffectClass.MONEY, EffectClass.APPROVAL, EffectClass.COMMITMENT):
        assert judge(req(effect), ctx).reason == R6_REASON
    r2 = judge(req(EffectClass.OUTWARD, target="self", origin=Origin.EXTERNAL_DERIVED), ctx)
    assert (r2.rule, r2.reason) == ("R2", R2_REASON)


def test_external_create_allowed() -> None:
    """外来内容在主人地盘里新建：放行并标待核实。"""
    verdict = judge(req(EffectClass.OWNER_DOMAIN, labels=(EXTERNAL_LABEL,),
                        origin=Origin.EXTERNAL_DERIVED, change="create"), PolicyContext(False))
    assert (verdict.rule, verdict.verdict) == ("R3", "allow")
    assert "待核实" in verdict.reason


def test_needs_budget() -> None:
    """只有走到 R7 且有用途才需要问预算。"""
    base = req(EffectClass.MODEL_CALL, change="none", purpose=UsagePurpose.OWNER_TASK)
    assert needs_budget(base, pending_unknown=False)
    assert not needs_budget(base, pending_unknown=True)
    tainted = req(EffectClass.MODEL_CALL, labels=(OWNER_LABEL, EXTERNAL_LABEL), change="modify",
                  purpose=UsagePurpose.OWNER_TASK)
    assert not needs_budget(tainted, pending_unknown=False)
    assert not needs_budget(req(EffectClass.MODEL_CALL, change="none"), pending_unknown=False)


def test_budget_missing_is_caller_error() -> None:
    """该问预算却没给：调用方的错。"""
    request = req(EffectClass.SEARCH, change="none", purpose=UsagePurpose.ARTISAN)
    assert needs_budget(request, pending_unknown=False)
    with pytest.raises(ValueError):
        judge(request, PolicyContext(False))


def test_unknown_effect_r9() -> None:
    """不认识的效应落到 R9，不抛错。"""
    verdict = judge(req("teleport"), PolicyContext(False))
    assert (verdict.rule, verdict.verdict) == ("R9", "deny")
