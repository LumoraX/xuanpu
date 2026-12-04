"""定期授权到点的管家侧（设计稿第 5.6 节、第 6.1 节第 8 条）：开一件委托、调 ``ScheduledTurns.run``。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from server.contexts.governance.api import GrantSchedule
from server.contexts.steward.commission.application.service import CommissionService
from server.contexts.steward.grants.schedule import GrantScheduleRunner
from server.kernel.models.ports import BudgetExceeded
from tests.fakes.scope import FakeScopeIssuer
from tests.server.governance.grants.rig import BUTLER, MAIL, A, at, draft, make_rig

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.scope import Label, Scope
    from tests.server.governance.grants.rig import GrantsRig


@dataclass
class RecordingTurns:
    """记下每次到点的一轮；``fail`` 时抛它。"""

    fail: Exception | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def run(self, scope: Scope, *, commission_id: str, brief: str, source: str,
                  labels: Sequence[Label]) -> None:
        """记下来（同一 source 由真实现保证幂等，这里只记）。"""
        if any(c["source"] == source for c in self.calls) and self.fail is None:
            return  # 同真实现：同一 source 办完再调是空操作
        self.calls.append({"actor": scope.actor.kind, "commission_id": commission_id,
                           "brief": brief, "source": source, "labels": tuple(labels)})
        if self.fail is not None:
            raise self.fail


def runner_for(rig: GrantsRig, turns: RecordingTurns,
               commission: CommissionService) -> GrantScheduleRunner:
    """接上装配里的授权、委托、通知。"""
    return GrantScheduleRunner(grants=lambda: rig.service, commission=lambda: commission,
                               turns=lambda: turns, notifier=lambda: rig.notifier,
                               issuer=FakeScopeIssuer)


def commissions(rig: GrantsRig) -> CommissionService:
    """真委托服务（按来源与交代去重），与授权共用存储与定时。"""
    return CommissionService(rig.storage, rig.scheduler, now=lambda: rig.clock.now)


async def _weekly(rig: GrantsRig) -> str:
    """一条每周一 09:00 把小结发给合伙人的授权（已生效）。"""
    weekly = GrantSchedule("weekly", "09:00", 1, "把上周小结拟好发给合伙人")
    g = await rig.service.propose(BUTLER, draft(effect="outward", actions=(MAIL,),
                                                schedule=weekly))
    await rig.service.confirm(A, g.id)
    return g.id


async def test_monday_nine_opens_one_commission() -> None:
    """上海周一 09:00：开一件委托（来源 grant:<id>:2026-12-07），调一次到点的一轮；重投只开一件。"""
    rig = make_rig()
    gid = await _weekly(rig)
    turns, commission = RecordingTurns(), commissions(rig)
    runner = runner_for(rig, turns, commission)
    await rig.advance_to(at(7, 1))
    due = await rig.events("governance.GrantScheduleDue")
    assert len(due) == 1
    await runner(due[0])
    await runner(due[0])
    opened = await commission.open_commissions(A)
    assert len(opened) == 1
    source = f"grant:{gid}:2026-12-07"
    assert turns.calls[0]["source"] == source and turns.calls[0]["brief"] == "把上周小结拟好发给合伙人"
    assert turns.calls[0]["commission_id"] == opened[0].id
    assert turns.calls[0]["actor"] == "system"
    assert len(turns.calls) == 1


async def test_closed_commission_not_run_again() -> None:
    """这次到点的委托已收口：重投不再办。"""
    rig = make_rig()
    await _weekly(rig)
    await rig.advance_to(at(7, 1))
    due = (await rig.events("governance.GrantScheduleDue"))[0]
    turns, commission = RecordingTurns(), commissions(rig)
    await runner_for(rig, turns, commission)(due)
    [item] = await commission.open_commissions(A)
    await commission.close(BUTLER, item.id, "发了")
    await runner_for(rig, RecordingTurns(), commission)(due)
    assert len(turns.calls) == 1


async def test_revoked_before_run_does_nothing() -> None:
    """到点事件送到时授权已收回：不开委托、不办。"""
    rig = make_rig()
    gid = await _weekly(rig)
    await rig.advance_to(at(7, 1))
    due = (await rig.events("governance.GrantScheduleDue"))[0]
    await rig.service.revoke(A, gid)
    turns, commission = RecordingTurns(), commissions(rig)
    await runner_for(rig, turns, commission)(due)
    assert turns.calls == [] and await commission.open_commissions(A) == []


async def test_budget_exceeded_notifies_and_keeps_commission() -> None:
    """本月用量到上限：发一条 result 通知（不占主动名额），委托留着、不重试。"""
    rig = make_rig()
    await _weekly(rig)
    await rig.advance_to(at(7, 1))
    due = (await rig.events("governance.GrantScheduleDue"))[0]
    turns, commission = RecordingTurns(fail=BudgetExceeded("到上限了")), commissions(rig)
    await runner_for(rig, turns, commission)(due)
    sent = rig.notifier.delivered("own_a")
    assert len(sent) == 1
    n = sent[0]
    assert (n.kind, n.proactive) == ("result", False) and "本月用量到了上限" in n.body
    opened = await commission.open_commissions(A)
    assert len(opened) == 1 and n.ref == opened[0].id
