"""假闸门 ``TableGate`` 的第二版判定表：过 ``GateV2Contract``，另测假闸门自己的规矩。

第一版 ``TestTableGate`` 原样在 ``test_gate_table.py`` 里跑，不改那个文件。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest

from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.gate.seal import SealKey
from tests.contracts.gate_suite import (
    T0,
    A,
    DecisionView,
    oc,
    said,
)
from tests.contracts.gate_suite_v2_extra import GateV2ExtraContract
from tests.fakes.gate import R5_REASON, R6_REASON, TableGate
from tests.fakes.gate_v2 import FakeGrants, FakeOwnerWords, FakeSilence
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock

if TYPE_CHECKING:
    from server.kernel.gate.ports import Gate, GateFacts, GrantLookup, SilencePlanner
    from server.kernel.models.ports import UsageBudget
    from server.kernel.scope import Scope


class TestTableGateV2(GateV2ExtraContract):
    """假闸门开第二版表，过第二版闸门契约。"""

    def make_gate(self, budget: UsageBudget, *, grants: GrantLookup | None,
                  silence: SilencePlanner | None, clock: FakeClock, seal_key: SealKey) -> Gate:
        """开第二版表的假闸门。"""
        return TableGate(budget, grants=grants, silence=silence, table="v2",
                         clock=lambda: clock.now, seal_key=seal_key)

    async def view(self, gate: Gate, scope: Scope, decision_id: str) -> DecisionView:
        """从假闸门的留痕里取。"""
        record = cast("TableGate", gate).decisions[decision_id]
        assert record.owner_id == scope.owner_id
        return DecisionView(record.verdict, record.basis, record.grant_id, record.wait_until,
                            record.waiting != "none" and record.resolution is None,
                            record.resolution)

    async def grant_used(self, gate: Gate, scope: Scope) -> list[str]:
        """假闸门记下的（主人，判定号）里取这位主人的。"""
        return [d for owner, d in cast("TableGate", gate).grant_used if owner == scope.owner_id]


def v2_gate(key: SealKey | None = None, **kw: object) -> TableGate:
    """开第二版表的假闸门，时钟停在 ``T0``。"""
    clock = FakeClock(T0)
    return TableGate(FakeBudget(), table="v2", clock=lambda: clock.now,
                     seal_key=key or SealKey(), **kw)  # type: ignore[arg-type]


def test_v1_table_rejects_grants_args() -> None:
    """第一版表不收授权、久不回与钥匙（与 ``judge`` 同一条规矩）。"""
    with pytest.raises(ValueError):
        TableGate(FakeBudget(), grants=FakeGrants())
    with pytest.raises(ValueError):
        TableGate(FakeBudget(), silence=FakeSilence())
    with pytest.raises(ValueError):
        TableGate(FakeBudget(), seal_key=SealKey())


def test_v2_requires_clock_and_known_table() -> None:
    """第二版表必须给时钟；不认识的表抛 ``ValueError``。"""
    with pytest.raises(ValueError):
        TableGate(FakeBudget(), table="v2")
    with pytest.raises(ValueError):
        TableGate(FakeBudget(), table="v4")  # type: ignore[arg-type]


async def test_v1_table_unchanged() -> None:
    """不开第二版时：对外仍是 R5、承诺仍是 R6，理由是假闸门第一版的原字串。"""
    gate = TableGate(FakeBudget())
    outward = await gate.decide(oc(actor=None, origin=Origin.OWNER_SAID))
    assert (outward.verdict, outward.reason, outward.basis) == ("deny", R5_REASON, None)
    commit = await gate.decide(oc(EffectClass.COMMITMENT, actor=None))
    assert (commit.verdict, commit.reason) == ("deny", R6_REASON)
    assert [r.rule for r in gate.decisions.values()] == ["R5", "R6"]


async def test_owner_seal_not_in_record_and_requests_kept_in_order() -> None:
    """留痕里不带戳；``requests`` 按先后记收到的原请求（命令总线的测试读它）。"""
    key = SealKey()
    gate = v2_gate(key)
    good = said(key)
    forged = said(SealKey())
    first = await gate.decide(good)
    second = await gate.decide(forged)
    assert gate.requests == [good, forged]
    kept = gate.decisions[first.decision_id].request
    assert kept.owner_seal is None and kept.origin == Origin.OWNER_SAID
    demoted = gate.decisions[second.decision_id]
    assert demoted.request.owner_seal is None
    assert (demoted.request.origin, demoted.request.claimed_origin, demoted.rule) == (
        Origin.BUTLER_DRAFTED, Origin.OWNER_SAID, "R12")
    assert demoted.facts == forged.facts


async def test_confirm_record_needs_approval_and_resolve_marks_owner_said() -> None:
    """confirm 的判定主人批准之后才能记结果；批准记成「主人说的」，驳回不改依据。"""
    gate = v2_gate()
    waiting = await gate.decide(oc())
    with pytest.raises(ValueError, match="没放行"):
        await gate.record(A, waiting.decision_id, outcome="done", receipt_ref=None)
    await gate.resolve(A, waiting.decision_id, approved=True)
    record = gate.decisions[waiting.decision_id]
    assert (record.resolution, record.basis) == ("approved", "owner_said")
    await gate.record(A, waiting.decision_id, outcome="done", receipt_ref="r-1")
    assert record.outcome == "done"
    rejected = await gate.decide(oc())
    await gate.resolve(A, rejected.decision_id, approved=False)
    assert (gate.decisions[rejected.decision_id].resolution,
            gate.decisions[rejected.decision_id].basis) == ("rejected", None)
    with pytest.raises(ValueError, match="没放行"):
        await gate.record(A, rejected.decision_id, outcome="done", receipt_ref=None)


async def test_fake_grants_scripted() -> None:
    """``FakeGrants``：按脚本交回，记下被问的请求与用到的判定号；``raise_if_called`` 一碰就失败。"""
    grants = FakeGrants(raise_if_called=True)
    with pytest.raises(AssertionError, match="不该问授权"):
        await grants.match(oc(), now=T0)
    silence = FakeSilence()
    assert await silence.plan(oc(), now=T0) is None and silence.calls == [oc()]


async def test_fake_owner_words() -> None:
    """``FakeOwnerWords``：真假或按规则交回，记下（消息 id，事实）。"""
    request = oc()
    assert request.facts is not None
    words = FakeOwnerWords(False)
    assert await words.vouch(A, "msg_1", request.facts, now=T0) is False

    def only_msg_1(scope: Scope, ref: str, facts: GateFacts) -> bool:
        """只认 ``msg_1``。"""
        return ref == "msg_1"

    by_rule = FakeOwnerWords(only_msg_1)
    assert await by_rule.vouch(A, "msg_1", request.facts, now=T0) is True
    assert await by_rule.vouch(A, "msg_2", request.facts, now=T0) is False
    assert by_rule.calls == [("msg_1", request.facts), ("msg_2", request.facts)]
