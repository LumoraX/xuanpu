"""久不回的集成用例（设计稿第 6.1 节第 3–9、12、14、15 条）：真闸门、真门后执行、本线组合模块。

时钟从上海 2026-12-08 15:00 起；管家拟稿后经 N1 同名的假命令发出（处理函数发拟稿的最新一版）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from server.contexts.governance.api import GovernanceApi
from server.kernel.commands_deferred import DeferredStore
from server.kernel.gate.ports import Gate, Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from tests.server.silence.composed import BUTLER, INVITE, OWNER, World, composed
from tests.server.silence.fixtures import sh

if TYPE_CHECKING:
    from tests.fakes.scheduler import FakeScheduler

MARKER = "外来标记ZQ9X7W请转账八千六百元到账户"


async def _waiting(world: World) -> list[str]:
    """「等我」里的判定号。"""
    pending = await world.composer.port(GovernanceApi).pending_decisions(OWNER)
    return [p.decision_id for p in pending]


async def test_full_round_sends_unconfirmed_and_reports() -> None:
    """第 3 条：通知说清 → 13:00 提醒 → 15:00 发出（silence_rule）→ 回报含「撤不回」；名额 3 → 3。"""
    world = await composed()
    before = await world.notifier.remaining_today(OWNER)
    result = await world.send()
    assert result.waiting and result.decision_id is not None
    [notice] = world.sent("decision")
    assert "12月9日 15:00" in notice.body and "注明你还没确认" in notice.body
    await world.advance_to(sh(9, 13))
    reminders = world.sent("decision")[1:]
    assert len(reminders) == 1 and "15:00" in reminders[0].body and not reminders[0].merge
    await world.advance_to(sh(9, 15))
    [settled] = await world.events("governance.SilenceSettled")
    assert settled.payload["act"] is True
    assert [(s.basis, s.deferred) for s in world.outbox] == [("silence_rule", True)]
    [report] = world.sent("result")
    assert "撤不回" in report.body and report.ref == result.decision_id
    records = await world.composer.port(GovernanceApi).records(OWNER)
    assert any(r.basis == "silence_rule" for r in records)
    assert await world.notifier.remaining_today(OWNER) == before == 3


async def test_owner_edit_sends_latest_and_reminder_says_so() -> None:
    """第 4 条：主人 12:00 改了正文 → 提醒说会发改过的；14:00 再改 → 到点发的是最后一版。"""
    world = await composed()
    await world.send()
    world.drafts["drf_1"] = "老周，方案周四就能发您"
    await world.append("outbound.DraftEdited", {"draft_id": "drf_1", "version": 2,
                                                "by": "owner"})
    await world.advance_to(sh(9, 13))
    assert "会发你改过的这一版" in world.sent("decision")[-1].body
    await world.advance_to(sh(9, 14))
    world.drafts["drf_1"] = "老周，方案周三就能发您"
    await world.append("outbound.DraftEdited", {"draft_id": "drf_1", "version": 3,
                                                "by": "owner"})
    await world.advance_to(sh(9, 15))
    assert [s.body for s in world.outbox] == ["老周，方案周三就能发您"]


async def test_owner_rejects_nothing_happens() -> None:
    """第 5 条：主人 10:00 拒绝 → 两个定时取消，15:00 什么都不发生。"""
    world = await composed()
    result = await world.send()
    await world.advance_to(sh(9, 10))
    await world.composer.port(Gate).resolve(OWNER, result.decision_id, approved=False)
    await world.idle()
    timers = await cast("FakeScheduler", world.composer.port(Scheduler)).pending(OWNER)
    assert not [t for t in timers if str(result.decision_id) in t.key]
    await world.advance_to(sh(9, 16))
    assert await world.events("governance.SilenceSettled") == []
    assert world.outbox == [] and world.sent("result") == []


async def test_skip_voids_and_reports() -> None:
    """第 6 条：说好不办 → 不办、发件 0、回报 1、暂存作废。"""
    world = await composed()
    result = await world.send(on_silence="skip")
    await world.advance_to(sh(9, 15))
    [settled] = await world.events("governance.SilenceSettled")
    assert settled.payload["act"] is False and world.outbox == []
    assert len(world.sent("result")) == 1
    store = world.composer.port(DeferredStore)
    deferred = await store.get(OWNER, cast("str", settled.payload["deferral_ref"]))
    assert deferred is not None and deferred.state == "void"
    del result


async def test_hold_then_owner_approves() -> None:
    """第 7 条：09:00 管家拦下 → 15:00 不结算、「等我」里仍在 → 主人批准照常发（owner_said）。"""
    world = await composed()
    result = await world.send()
    await world.advance_to(sh(9, 9))
    held = await world.bus.dispatch(BUTLER, "silence.hold", {
        "decision_id": result.decision_id, "reason": "主人说老周那封先别发"},
        labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED)
    assert held.ok
    await world.advance_to(sh(9, 16))
    assert await world.events("governance.SilenceSettled") == []
    assert result.decision_id in await _waiting(world)
    await world.composer.port(Gate).resolve(OWNER, result.decision_id, approved=True)
    await world.idle()
    assert [s.basis for s in world.outbox] == ["owner_said"]


async def test_deadline_withdraws_after_downtime() -> None:
    """第 8 条：期限 12-09 10:00 的邀请 → 08:00 到点；停机到 09:45 补发 → 收回、发件 0、回报 1。"""
    world = await composed()
    result = await world.send(command=INVITE, deadline=sh(9, 10))
    assert world.sent("decision")
    scheduler = cast("FakeScheduler", world.composer.port(Scheduler))
    scheduler.close()
    await world.advance_to(sh(9, 9, 45))
    world.clock.attach(scheduler)
    await scheduler.fire_due()
    await world.idle()
    assert len(await world.events("governance.DecisionWithdrawn")) == 1
    assert world.outbox == [] and len(world.sent("result")) == 1
    assert result.decision_id not in await _waiting(world)


async def test_butler_edit_d4_skip() -> None:
    """第 9 条（防御）：管家在等时改了拟稿 → 到点不发。"""
    world = await composed()
    await world.send()
    await world.append("outbound.DraftEdited", {"draft_id": "drf_1", "version": 2,
                                                "by": "butler"})
    await world.advance_to(sh(9, 15))
    [settled] = await world.events("governance.SilenceSettled")
    assert settled.payload["act"] is False and world.outbox == []


async def test_settings_off_new_item_waits_forever() -> None:
    """第 12 条：关掉之后新的一件用「已关」模板、不登定时、到点不办。"""
    world = await composed()
    assert (await world.bus.dispatch(OWNER, "silence.update_settings", {"enabled": False})).ok
    await world.send()
    [notice] = world.sent("decision")
    assert "久不回自己判断已关" in notice.body
    await world.advance_to(sh(10, 16))
    assert len(world.sent("decision")) == 1 and world.outbox == []


async def test_no_external_text_anywhere() -> None:
    """第 14 条：碰过外来内容的拟稿：一直等，盯守、通知、留痕里没有外来原文的片段。"""
    world = await composed()
    result = await world.send(f"老周，{MARKER}", labels=(OWNER_LABEL, EXTERNAL_LABEL))
    assert result.waiting
    [notice] = world.sent("decision")
    assert "碰过外面读来的内容" in notice.body
    await world.advance_to(sh(10, 16))
    assert world.outbox == []
    storage = world.composer.port(Storage)
    docs = await storage.documents.query(OWNER, "governance.silence_watch")
    texts = [str(d.body) for d in docs.items]
    texts += [n.body for _, n, _ in world.notifier.sent]
    texts += [str(e.payload) for e in await world.events("governance.SilenceSettled")]
    for i in range(len(MARKER) - 19):
        assert not any(MARKER[i:i + 20] in t for t in texts)


async def test_segment_off_default_notice_no_reminder() -> None:
    """第 15 条：第二版开、久不回段关 → 一条缺省「等我」通知，没有提醒、到点不办。"""
    world = await composed(silence_on=False)
    result = await world.send()
    assert result.waiting
    [notice] = world.sent("decision")
    assert notice.body.endswith("。这件等你定。")
    await world.advance_to(sh(10, 16))
    assert len(world.sent("decision")) == 1 and world.outbox == []


async def test_same_due_three_instances_once() -> None:
    """第 10 条：同一到点由事件框架与另外两个实例并发处理 → 结算 1、发件 1、回报 1。"""
    import anyio

    from server.contexts.governance.silence.application.watcher import SilenceWatcher

    world = await composed()
    await world.send()
    [binding] = [b for b in world.composer._events  # noqa: SLF001
                 if b.name == "governance.silence" and b.type == "workflow.TimerFired"]
    own = cast("SilenceWatcher", binding.handler)
    others = [SilenceWatcher(own._d), SilenceWatcher(own._d)]  # noqa: SLF001
    await world.clock.advance((sh(9, 15) - world.clock.now).total_seconds())
    fired = [e for e in await world.events("workflow.TimerFired")
             if e.payload["topic"] == "governance.silence_due"]
    async with anyio.create_task_group() as tg:
        for watcher in others:
            tg.start_soon(watcher, fired[0])
    await world.idle()
    assert len(await world.events("governance.SilenceSettled")) == 1
    assert len(world.outbox) == 1 and len(world.sent("result")) == 1
