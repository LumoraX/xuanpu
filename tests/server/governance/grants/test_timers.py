"""到期、到期前提醒、提议作废与定期到点（设计稿第 5.6 节、第 6.1 节第 7、8 条）。"""

from __future__ import annotations

from datetime import date, timedelta

from server.contexts.governance.api import GrantSchedule
from tests.server.governance.grants.rig import BUTLER, MAIL, T0, A, at, draft, make_rig


async def _active(rig, d):  # type: ignore[no-untyped-def]
    """提出并确认。"""
    g = await rig.service.propose(BUTLER, d)
    return await rig.service.confirm(A, g.id)


async def test_expiry_notice_seven_days_before() -> None:
    """``until − 7 天`` 一条主动的 concern 通知，ref 是授权号；到 ``until`` 一条 ``GrantExpired``。"""
    rig = make_rig()
    g = await _active(rig, draft(until=T0 + timedelta(days=30)))
    await rig.advance_to(T0 + timedelta(days=23) - timedelta(seconds=1))
    assert rig.notifier.delivered("own_a") == []
    await rig.advance_to(T0 + timedelta(days=23))
    sent = rig.notifier.delivered("own_a")
    assert len(sent) == 1
    n = sent[0]
    assert (n.kind, n.urgency, n.ref, n.proactive) == ("concern", "digest", g.id, True)
    assert g.summary in n.body and "更多 · 长期授权" in n.body
    await rig.advance_to(T0 + timedelta(days=30))
    expired = await rig.events("governance.GrantExpired")
    assert [e.payload for e in expired] == [{"grant_id": g.id}]
    assert expired[0].actor.kind == "system"
    got = await rig.service.record(A, g.id)
    assert got.grant.state == "expired" and got.expired_at == T0 + timedelta(days=30)


async def test_extended_old_notice_not_sent() -> None:
    """延期之后，旧的提醒不发，新的到期照新日期。"""
    rig = make_rig()
    g = await _active(rig, draft(until=T0 + timedelta(days=30)))
    await rig.advance_to(T0 + timedelta(days=10))
    await rig.service.extend(A, g.id, T0 + timedelta(days=90))
    await rig.advance_to(T0 + timedelta(days=31))
    assert rig.notifier.delivered("own_a") == []
    assert await rig.events("governance.GrantExpired") == []
    await rig.advance_to(T0 + timedelta(days=83))
    assert len(rig.notifier.delivered("own_a")) == 1


async def test_short_grant_no_notice() -> None:
    """生效 10 天的授权不提醒（卡上已写日期）；到期照常。"""
    rig = make_rig()
    await _active(rig, draft(until=T0 + timedelta(days=10)))
    await rig.advance_to(T0 + timedelta(days=11))
    assert rig.notifier.delivered("own_a") == []
    assert len(await rig.events("governance.GrantExpired")) == 1


async def test_proposal_expires_after_seven_days() -> None:
    """提议 7 天没确认变 expired；确认了的不受影响。"""
    rig = make_rig()
    idle = await rig.service.propose(BUTLER, draft())
    kept = await _active(rig, draft())
    await rig.advance_to(T0 + timedelta(days=7))
    assert (await rig.service.record(A, idle.id)).grant.state == "expired"
    assert (await rig.service.record(A, kept.id)).grant.state == "active"
    assert [e.payload["grant_id"] for e in await rig.events("governance.GrantExpired")] == [
        idle.id]


async def test_revoke_cancels_timers() -> None:
    """收回后定时全部取消：不再提醒、不再发到期。"""
    rig = make_rig()
    g = await _active(rig, draft(until=T0 + timedelta(days=30)))
    assert await rig.scheduler.pending(A)
    await rig.service.revoke(A, g.id)
    assert [t for t in await rig.scheduler.pending(A) if t.topic.startswith("grants.")] == []
    await rig.advance_to(T0 + timedelta(days=31))
    assert rig.notifier.delivered("own_a") == []
    assert await rig.events("governance.GrantExpired") == []


async def test_weekly_schedule_due_monday_nine() -> None:
    """``weekly day=1 at=09:00``：上海周一 09:00 发 ``GrantScheduleDue``，run_key 带本地日期；
    同一定时投两次只发一条；收回后不再触发。"""
    rig = make_rig()
    weekly = GrantSchedule("weekly", "09:00", 1, "把上周小结拟好发给合伙人")
    g = await _active(rig, draft(effect="outward", actions=(MAIL,), schedule=weekly))
    assert any(c.kind == "max_per_week" for c in g.scope.conditions)
    await rig.advance_to(at(7, 1))  # 上海 12-07 周一 09:00
    due = await rig.events("governance.GrantScheduleDue")
    assert [e.payload for e in due] == [{"grant_id": g.id, "run_key": f"grant:{g.id}:2026-12-07"}]
    fired = [e for e in await rig.events("workflow.TimerFired")
             if e.payload["topic"] == "grants.schedule"]
    await rig.handler(fired[-1])  # 重投
    assert len(await rig.events("governance.GrantScheduleDue")) == 1
    rec = await rig.service.record(A, g.id)
    assert rec.next_run_at == at(14, 1) and rec.runs[-1]["run_key"].endswith("2026-12-07")
    await rig.service.revoke(A, g.id)
    await rig.advance_to(at(14, 2))
    assert len(await rig.events("governance.GrantScheduleDue")) == 1


async def test_redelivered_due_still_rearms() -> None:
    """到点记了 runs 却没排上下一次（排定时出错）：重投时照样排上，不会从此断掉。"""
    rig = make_rig()
    weekly = GrantSchedule("weekly", "09:00", 1, "把上周小结拟好发给合伙人")
    g = await _active(rig, draft(effect="outward", actions=(MAIL,), schedule=weekly))
    await rig.advance_to(at(7, 1))
    await rig.scheduler.cancel(A, key=f"grants.schedule:{g.id}")  # 模拟提交后排定时失败
    fired = [e for e in await rig.events("workflow.TimerFired")
             if e.payload["topic"] == "grants.schedule"]
    await rig.handler(fired[-1])
    pending = [t for t in await rig.scheduler.pending(A) if t.topic == "grants.schedule"]
    assert [t.at for t in pending] == [at(14, 1)]
    assert len(await rig.events("governance.GrantScheduleDue")) == 1


async def test_once_schedule_runs_once() -> None:
    """一次性时间表：到那天那个时刻发一次，之后不再排。"""
    rig = make_rig()
    once = GrantSchedule("once", "09:00", 0, "催老李交报价", on=date(2026, 12, 3))
    g = await _active(rig, draft(effect="outward", actions=(MAIL,), schedule=once))
    await rig.advance_to(at(10, 1))
    due = await rig.events("governance.GrantScheduleDue")
    assert [e.payload["run_key"] for e in due] == [f"grant:{g.id}:2026-12-03"]
    assert [t for t in await rig.scheduler.pending(A) if t.topic == "grants.schedule"] == []
