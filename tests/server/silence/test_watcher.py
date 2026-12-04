"""盯守处理器（设计稿第 5.3–5.7 节）：建、关、记改稿、提醒、到点、回报、对账、清扫。

真闸门（第二版表、真规划器）判定，事件由测试台按顺序交给处理器；门后执行不在这里，「办了」的结果
由用例经 ``Gate.record`` 记下。时钟从上海 2026-12-08 15:00 起。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from server.contexts.governance.silence.application.deps import due_key, remind_key
from server.contexts.governance.silence.application.watcher import SilenceWatcher
from server.contexts.governance.silence.domain.settings import SilenceSettings
from server.kernel.gate.ports import SilenceNotDue
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.server.silence.fixtures import FACTS, sh
from tests.server.silence.rig import OWNER, make_rig


async def _timers(rig) -> set[str]:  # type: ignore[no-untyped-def]
    """还没触发的定时键。"""
    return {t.key for t in await rig.scheduler.pending(OWNER)}


async def test_confirm_builds_waiting_watch_and_timers() -> None:
    """能等的：盯守 waiting、两个定时、SilenceScheduled；提醒时刻与规划一致。"""
    rig = make_rig()
    d = await rig.decide()
    assert d.verdict == "confirm" and d.wait_until == sh(9, 15)
    watch = await rig.watch(d.decision_id)
    assert (watch.state, watch.wait_until, watch.remind_at) == ("waiting", sh(9, 15), sh(9, 13))
    assert {due_key(d.decision_id), remind_key(d.decision_id)} <= await _timers(rig)
    [scheduled] = await rig.events("governance.SilenceScheduled")
    assert scheduled.payload["on_silence"] == "do"
    # 重投：不重复建、不重复发事件
    for envelope in await rig.events("governance.GateDecided"):
        await rig.watcher(envelope)
    assert len(await rig.events("governance.SilenceScheduled")) == 1


async def test_tainted_builds_open_watch_without_timers() -> None:
    """染了外来：一直等，盯守 open、不登定时。"""
    rig = make_rig()
    d = await rig.decide(input_labels=(OWNER_LABEL, EXTERNAL_LABEL))
    assert d.wait_until is None
    assert (await rig.watch(d.decision_id)).state == "open"
    assert not {k for k in await _timers(rig) if k.startswith("silence:due")}


async def test_owner_rejects_closes_and_cancels() -> None:
    """主人 10:00 拒绝：两个定时取消，到点什么都不发生。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.advance_to(sh(9, 10))
    await rig.gate.resolve(OWNER, d.decision_id, approved=False)
    await rig.pump()
    assert (await rig.watch(d.decision_id)).state == "closed"
    assert not {due_key(d.decision_id), remind_key(d.decision_id)} & await _timers(rig)
    await rig.advance_to(sh(9, 16))
    assert await rig.events("governance.SilenceSettled") == []


async def test_remind_once_with_merge_false() -> None:
    """13:00 提醒一次：decision、merge=False、含 15:00；记 reminded_at、发 SilenceReminded。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.advance_to(sh(9, 13))
    [reminder] = rig.sent("decision")
    assert reminder.merge is False and reminder.ref == d.decision_id and "15:00" in reminder.body
    assert not reminder.proactive and "改过" not in reminder.body
    assert (await rig.watch(d.decision_id)).reminded_at == sh(9, 13)
    assert len(await rig.events("governance.SilenceReminded")) == 1
    # 重投不再发
    await rig.watcher.settler.remind(OWNER, d.decision_id)
    assert len(rig.sent("decision")) == 1


async def test_remind_mentions_owner_edit() -> None:
    """主人改过拟稿：提醒说会发改过的这一版。"""
    rig = make_rig()
    d = await rig.decide()
    async with rig.storage.unit_of_work(OWNER) as uow:
        uow.events.append("outbound.DraftEdited", {"draft_id": "drf_1", "version": 2,
                                                   "by": "owner"}, label=OWNER_LABEL)
    await rig.pump()
    assert (await rig.watch(d.decision_id)).owner_edits == 1
    await rig.advance_to(sh(9, 13))
    assert "会发你改过的这一版" in rig.sent("decision")[0].body


async def test_late_reminder_not_sent() -> None:
    """迟到的提醒（停机后补发，已过 wait_until）不发。"""
    rig = make_rig()
    d = await rig.decide()
    rig.scheduler.close()
    await rig.clock.advance((sh(9, 16) - rig.clock.now).total_seconds())
    rig.clock.attach(rig.scheduler)
    await rig.watcher.settler.remind(OWNER, d.decision_id)
    assert rig.sent("decision") == []


async def test_due_act_settles_and_reports_after_effect() -> None:
    """15:00 D5：settle(act=True)；结果 done 后回报一条（含撤不回），盯守 closed。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.advance_to(sh(9, 15))
    [settled] = await rig.events("governance.SilenceSettled")
    assert settled.payload["act"] is True and settled.actor.kind == "butler"
    assert (await rig.watch(d.decision_id)).state == "settled"
    assert rig.sent("result") == []
    await rig.gate.record(OWNER, d.decision_id, outcome="done", receipt_ref=None)
    await rig.pump()
    [report] = rig.sent("result")
    assert "撤不回" in report.body and "注明你还没确认" in report.body
    assert report.urgency == "digest" and not report.proactive
    assert (await rig.watch(d.decision_id)).state == "closed"


@pytest.mark.parametrize(("outcome", "count", "urgency"), [("failed", 1, "interrupt"),
                                                           ("unknown", 0, None)])
async def test_effect_failed_and_unknown(outcome: str, count: int, urgency: str | None) -> None:
    """没办成回报一条打断的；结果不明不另发（W3-0 已发「等我」），只记下并关掉。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.advance_to(sh(9, 15))
    await rig.gate.record(OWNER, d.decision_id, outcome=outcome, receipt_ref=None)
    await rig.pump()
    results = rig.sent("result")
    assert len(results) == count
    if urgency:
        assert results[0].urgency == urgency
    watch = await rig.watch(d.decision_id)
    assert watch.state == "closed" and watch.reported_at is not None


async def test_skip_settles_false_and_reports() -> None:
    """说好不办：settle(act=False)，立即回报一条。"""
    rig = make_rig()
    await rig.decide(on_silence="skip")
    await rig.advance_to(sh(9, 15))
    [settled] = await rig.events("governance.SilenceSettled")
    assert settled.payload["act"] is False
    [report] = rig.sent("result")
    assert "先没办" in report.body and "说好了没回就先不办" in report.body


async def test_butler_edit_d4_skip() -> None:
    """管家在等时改了拟稿（防御）：D4 不发。"""
    rig = make_rig()
    d = await rig.decide()
    async with rig.storage.unit_of_work(OWNER) as uow:
        uow.events.append("outbound.DraftEdited", {"draft_id": "drf_1", "version": 2,
                                                   "by": "butler"}, label=OWNER_LABEL)
    await rig.pump()
    await rig.advance_to(sh(9, 15))
    [settled] = await rig.events("governance.SilenceSettled")
    assert settled.payload["act"] is False and "改过" in settled.payload["reason"]
    del d


async def test_deadline_d1_withdraws_after_downtime() -> None:
    """期限 12-09 10:00 → 08:00 到点；停机到 09:45 补发 → D1 收回、回报一条。"""
    rig = make_rig()
    d = await rig.decide(facts=replace(FACTS, deadline=sh(9, 10), channel="invite"),
                         action="outbound.send_invite")
    assert d.wait_until == sh(9, 8)
    rig.scheduler.close()
    await rig.clock.advance((sh(9, 9, 45) - rig.clock.now).total_seconds())
    rig.clock.attach(rig.scheduler)
    await rig.scheduler.fire_due()
    await rig.pump()
    assert len(await rig.events("governance.DecisionWithdrawn")) == 1
    assert await rig.events("governance.SilenceSettled") == []
    [report] = rig.sent("result")
    assert "没有办" in report.body
    assert (await rig.watch(d.decision_id)).state == "closed"


async def test_downtime_d2_skips() -> None:
    """没有期限、停机 30 小时：D2 不办。"""
    rig = make_rig()
    await rig.decide()
    rig.scheduler.close()
    await rig.clock.advance(54 * 3600)
    rig.clock.attach(rig.scheduler)
    await rig.scheduler.fire_due()
    await rig.pump()
    [settled] = await rig.events("governance.SilenceSettled")
    assert settled.payload["act"] is False and "耽搁" in settled.payload["reason"]


async def test_held_not_settled() -> None:
    """拦下的到点不结算。"""
    rig = make_rig()
    d = await rig.decide()
    from server.contexts.governance.silence.adapters.documents import update_watch
    from server.contexts.governance.silence.domain import watch as w

    await update_watch(rig.storage, OWNER, d.decision_id,
                       lambda cur: w.hold(cur, "主人说先别发", rig.clock.now))
    await rig.advance_to(sh(9, 16))
    assert await rig.events("governance.SilenceSettled") == []
    assert (await rig.watch(d.decision_id)).state == "held"


async def test_owner_resolved_just_before_settle() -> None:
    """存了 judging 之后、结算之前主人拍了板：DecisionNotWaiting → closed，不回报。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.gate.resolve(OWNER, d.decision_id, approved=True)  # 不 pump：盯守还在 waiting
    from server.contexts.governance.silence.adapters.documents import update_watch
    from server.contexts.governance.silence.domain import watch as w
    from server.contexts.governance.silence.domain.due import DueVerdict

    await update_watch(rig.storage, OWNER, d.decision_id, lambda cur: w.judge(
        cur, DueVerdict("act", "D5", "你到 15:00 没回，按说好的办了"), rig.clock.now))
    await rig.watcher.settler.resume(OWNER, await rig.watch(d.decision_id))
    watch = await rig.watch(d.decision_id)
    assert (watch.state, watch.close_reason) == ("closed", "owner_resolved")
    assert rig.sent("result") == []


async def test_clock_rollback_back_to_waiting(caplog: pytest.LogCaptureFixture) -> None:
    """时钟回拨：SilenceNotDue → 回 waiting、按原时刻重登，记 WARNING；之后正常结算一次。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.advance_to(sh(9, 14))
    from server.contexts.governance.silence.adapters.documents import update_watch
    from server.contexts.governance.silence.domain import watch as w
    from server.contexts.governance.silence.domain.due import DueVerdict

    await update_watch(rig.storage, OWNER, d.decision_id, lambda cur: w.judge(
        cur, DueVerdict("act", "D5", "按说好的办了"), rig.clock.now))
    await rig.watcher.settler.resume(OWNER, await rig.watch(d.decision_id))
    assert (await rig.watch(d.decision_id)).state == "waiting"
    assert due_key(d.decision_id) in await _timers(rig)
    assert SilenceNotDue.code in caplog.text
    await rig.advance_to(sh(9, 15))
    assert len(await rig.events("governance.SilenceSettled")) == 1


async def test_two_watchers_settle_once() -> None:
    """同一到点交给两个实例并发处理：结算 1 次、不办的回报 1 条。"""
    import anyio

    rig = make_rig()
    d = await rig.decide(on_silence="skip")
    other = SilenceWatcher(rig.deps)
    await rig.clock.advance((sh(9, 15) - rig.clock.now).total_seconds())
    [fired] = [e for e in await rig.storage.read(OWNER, after_seq=rig.seen)
               if e.type == "workflow.TimerFired" and e.payload["topic"].endswith("due")]
    async with anyio.create_task_group() as tg:
        tg.start_soon(rig.watcher, fired)
        tg.start_soon(other, fired)
    assert len(await rig.events("governance.SilenceSettled")) == 1
    assert len(rig.sent("result")) == 1
    assert (await rig.watch(d.decision_id)).state == "closed"


async def test_restart_resumes_judging_and_reports() -> None:
    """崩在「存了 judging、还没 settle」：对账续上，结果相同；崩在 settle 之后回报之前：补报一次。"""
    rig = make_rig()
    d = await rig.decide(on_silence="skip")
    from server.contexts.governance.silence.adapters.documents import update_watch
    from server.contexts.governance.silence.domain import watch as w
    from server.contexts.governance.silence.domain.due import DueVerdict

    await rig.clock.advance((sh(9, 15) - rig.clock.now).total_seconds() - 1)
    await rig.scheduler.cancel(OWNER, key=due_key(d.decision_id))
    await rig.clock.advance(1)
    verdict = DueVerdict("skip", "D3", "你没回，按说好的先不办")
    await update_watch(rig.storage, OWNER, d.decision_id,
                       lambda cur: w.judge(cur, verdict, rig.clock.now))
    await SilenceWatcher(rig.deps).reconcile_all()
    assert len(await rig.events("governance.SilenceSettled")) == 1
    assert len(rig.sent("result")) == 1
    # 崩在 settle 之后、回报之前（盯守 settled、没 reported）：再对账补报，且只补一次
    rig2 = make_rig()
    d2 = await rig2.decide(on_silence="skip")
    await rig2.advance_to(sh(9, 14, 59))
    await update_watch(rig2.storage, OWNER, d2.decision_id,
                       lambda cur: w.judge(cur, verdict, rig2.clock.now))
    await rig2.clock.advance(60)
    await rig2.gate.settle(OWNER.as_actor(w_butler()), d2.decision_id, act=False,
                           reason=verdict.reason)
    await update_watch(rig2.storage, OWNER, d2.decision_id,
                       lambda cur: w.settled(cur, rig2.clock.now))
    await SilenceWatcher(rig2.deps).reconcile_all()
    await SilenceWatcher(rig2.deps).reconcile_all()
    assert len(rig2.sent("result")) == 1


def w_butler():  # type: ignore[no-untyped-def]
    """管家执行者。"""
    from server.contexts.governance.silence.application.deps import BUTLER

    return BUTLER


async def test_reconcile_rearms_missing_timers() -> None:
    """建了盯守、没来得及登定时：对账补登。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.deps.cancel_timers(OWNER, d.decision_id)
    await rig.watcher.reconcile(OWNER)
    assert {due_key(d.decision_id), remind_key(d.decision_id)} <= await _timers(rig)


async def test_discarded_draft_closes() -> None:
    """拟稿丢了：关掉、取消定时。"""
    rig = make_rig()
    d = await rig.decide()
    async with rig.storage.unit_of_work(OWNER) as uow:
        uow.events.append("outbound.DraftDiscarded", {"draft_id": "drf_1", "by": "owner",
                                                      "decision_id": d.decision_id},
                          label=OWNER_LABEL)
    await rig.pump()
    assert (await rig.watch(d.decision_id)).state == "closed"
    assert due_key(d.decision_id) not in await _timers(rig)


async def test_sweep_deletes_old_closed() -> None:
    """清扫删掉关了 30 天以上的。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.gate.resolve(OWNER, d.decision_id, approved=False)
    await rig.pump()
    await rig.clock.advance(timedelta(days=31).total_seconds())
    await rig.pump()
    from server.contexts.governance.silence.adapters.documents import load_watch

    assert await load_watch(rig.storage.documents, OWNER, d.decision_id) is None
    assert "silence:sweep" in await _timers(rig)


async def test_disabled_settings_new_one_open() -> None:
    """关掉久不回：新的一件不给期限，盯守 open。"""
    rig = make_rig()
    await rig.set_settings(SilenceSettings(enabled=False))
    d = await rig.decide()
    assert d.wait_until is None and (await rig.watch(d.decision_id)).state == "open"


async def test_blocked_after_due_closes_not_loops(caplog: pytest.LogCaptureFixture) -> None:
    """过了点闸门仍说不能自己办（这类事不许久不回）：关掉盯守、不重登定时、不回报。"""
    rig = make_rig()
    d = await rig.decide()

    async def refuse(*args: object, **kw: object) -> None:
        """闸门挡下。"""
        raise SilenceNotDue("碰过外面读来的内容")

    rig.gate.settle = refuse  # type: ignore[method-assign]
    await rig.advance_to(sh(9, 15))
    watch = await rig.watch(d.decision_id)
    assert (watch.state, watch.close_reason) == ("closed", "blocked")
    assert due_key(d.decision_id) not in await _timers(rig)
    assert rig.sent("result") == [] and "silence_not_due" in caplog.text


async def test_redelivered_confirm_rearms_timers() -> None:
    """建了盯守、没登上定时就失败重投：重投时照已存的补登。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.deps.cancel_timers(OWNER, d.decision_id)
    for envelope in await rig.events("governance.GateDecided"):
        await rig.watcher(envelope)
    assert {due_key(d.decision_id), remind_key(d.decision_id)} <= await _timers(rig)


async def test_reconcile_reports_known_outcome() -> None:
    """办了、结果已记在判定上，却没处理结果事件就崩了：对账按判定上的结果补报。"""
    rig = make_rig()
    d = await rig.decide()
    await rig.advance_to(sh(9, 15))
    await rig.gate.record(OWNER, d.decision_id, outcome="done", receipt_ref=None)
    await rig.watcher.reconcile(OWNER)  # 不 pump：结果事件没被处理
    assert len(rig.sent("result")) == 1
    await rig.pump()
    assert len(rig.sent("result")) == 1
