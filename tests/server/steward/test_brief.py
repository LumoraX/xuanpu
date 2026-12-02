"""晨报：按主人当地时刻排定、先问用量、一到三件、没事不发、一天一份。

覆盖验收 8（晨报那半）、9，以及 Review Focus 4（重投只一份）、5（时区与夏令时）。
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Any

from server.contexts.agenda.api import CommitmentDue
from server.contexts.governance.api import PendingDecision
from server.contexts.steward.application.brief import (
    BRIEF_KEY,
    BRIEF_TOPIC,
    BriefService,
    next_brief_at,
)
from server.kernel.models.ports import UsagePurpose
from server.kernel.notify import events as _notify_events  # noqa: F401 —— 登记 notify 事件
from server.kernel.notify.ports import NotifySettings
from server.kernel.scope import OWNER_LABEL, ScopeIssuer
from server.kernel.storage.ports import Storage
from tests.fakes.models import UNCONFIGURED, reply
from tests.server.steward.turn_rig import A, Rig, events, rig

SH = timezone(timedelta(hours=8))
HOUR = 3600.0
TO_LOCAL_EIGHT = 15 * HOUR
"""假时钟起点 2026-12-01 09:00Z（上海 17:00）到上海次日 08:00 的秒数。"""
_NUMBERED = re.compile(r"^\d+\. ", re.MULTILINE)


def _service(r: Rig) -> BriefService:
    """接好一个晨报服务，并在事件总线上登记定时处理器。"""
    w = r.w
    issuer: Any = w.ports[ScopeIssuer]
    storage: Any = w.ports[Storage]
    brief = BriefService(
        r.docs, storage=lambda: storage, scheduler=lambda: w.scheduler,
        notifier=lambda: w.notifier, profiles=lambda: w.profiles, budget=lambda: w.budget,
        model=lambda: w.model, agenda=lambda: w.agenda, governance=lambda: w.governance,
        followups=r.followups, attention=r.attention, issuer=lambda: issuer,
        section=r.section, clock=lambda: w.clock.now)
    w.events.on("workflow.TimerFired", brief.on_timer, name="steward.brief")
    return brief


async def _seven(r: Rig) -> None:
    """明天（上海 12 月 2 日）有 7 件可说的：3 处撞车、2 件到期承诺、2 件等主人定。"""
    a, day = r.w.agenda, datetime(2026, 12, 2, tzinfo=SH)
    slots = [("晨会", 9, 0, 10, 0), ("客户电话", 10, 10, 11, 0), ("评审", 11, 10, 12, 0),
             ("午后会", 14, 0, 15, 0), ("面试", 14, 30, 15, 30)]
    for title, h1, m1, h2, m2 in slots:
        await a.create_event(A, title, day.replace(hour=h1, minute=m1),
                             day.replace(hour=h2, minute=m2))
    await a.add_commitment(A, CommitmentDue("cmt_1", "给老王发报价单",
                                            day.replace(hour=18), "老王"))
    await a.add_commitment(A, CommitmentDue("cmt_2", "回复小李的方案",
                                            day.replace(hour=20), "小李"))
    for i, text in enumerate(("给供应商付款", "对外发布公告"), start=1):
        await r.w.governance.add_decision(A, PendingDecision(
            f"dec_{i}", text, r.w.clock.now, None))


async def _briefs(r: Rig) -> list[Any]:
    """送出（不论送达还是推迟）的晨报通知。"""
    return [n for _, n, _ in r.w.notifier.sent if n.kind == "brief"]


async def test_brief_at_local_eight() -> None:
    """验收 9 前半、验收 8：当地 8:00 一份晨报，1–3 条，写进对话，排好明天。"""
    r = rig()
    brief = _service(r)
    await _seven(r)
    await brief.ensure_scheduled(A)
    [timer] = await r.w.scheduler.pending(A, topic=BRIEF_TOPIC)
    assert timer.key == BRIEF_KEY and timer.at == datetime(2026, 12, 2, tzinfo=UTC)

    r.w.model.script = [reply("早上好，今天三件事：\n1. 撞车一\n2. 撞车二\n3. 撞车三")]
    await r.w.clock.advance(TO_LOCAL_EIGHT)
    await r.w.events.idle()

    delivered = r.w.notifier.delivered("own_a")
    assert [(n.kind, n.urgency, n.proactive, n.title) for n in delivered] == [
        ("brief", "digest", True, "晨报")]
    assert 1 <= len(_NUMBERED.findall(delivered[0].body)) <= 3
    [call] = r.w.model.calls
    assert call.purpose == UsagePurpose.PROACTIVE and tuple(call.request.tools) == ()
    replies = await events(r, "steward.ReplySent")
    assert [(e.actor.kind, e.payload["proactive"]) for e in replies] == [("butler", True)]
    [composed] = await events(r, "steward.BriefComposed")
    assert composed.payload["outcome"] == "delivered"
    assert composed.actor.kind == "butler"
    assert len(composed.payload["item_refs"]) == 3
    raised = await events(r, "steward.ConcernRaised")
    assert sorted(e.payload["surfaced"] for e in raised) == [False] * 4 + [True] * 3
    [timer] = await r.w.scheduler.pending(A, topic=BRIEF_TOPIC)
    assert timer.at == datetime(2026, 12, 3, tzinfo=UTC)


async def test_brief_skipped_when_budget_stops() -> None:
    """验收 9 后半：快到月上限，晨报不发，记 skipped_budget，照样排明天。"""
    r = rig()
    brief = _service(r)
    await _seven(r)
    r.w.budget.current = "near_cap"
    await brief.ensure_scheduled(A)
    await r.w.clock.advance(TO_LOCAL_EIGHT)
    await r.w.events.idle()

    assert r.w.notifier.sent == []
    assert r.w.model.calls == []
    [composed] = await events(r, "steward.BriefComposed")
    assert composed.payload["outcome"] == "skipped_budget"
    assert await events(r, "steward.ReplySent") == []
    [timer] = await r.w.scheduler.pending(A, topic=BRIEF_TOPIC)
    assert timer.at == datetime(2026, 12, 3, tzinfo=UTC)


async def test_brief_empty_day_not_sent() -> None:
    """风险 3：没有要紧事就不发，记 empty。"""
    r = rig()
    brief = _service(r)
    await brief.ensure_scheduled(A)
    await r.w.clock.advance(TO_LOCAL_EIGHT)
    await r.w.events.idle()

    assert r.w.notifier.sent == []
    assert r.w.model.calls == []
    [composed] = await events(r, "steward.BriefComposed")
    assert composed.payload["outcome"] == "empty"
    assert await r.docs.brief_for(A, datetime(2026, 12, 2).date()) is not None


async def test_brief_once_per_local_day() -> None:
    """Review Focus 4：同一 TimerFired 重投、再来一条同 topic 的定时，当天仍只一份。"""
    r = rig()
    brief = _service(r)
    await _seven(r)
    await brief.ensure_scheduled(A)
    r.w.model.script = [reply("早。\n1. 一\n2. 二\n3. 三")]
    await r.w.clock.advance(TO_LOCAL_EIGHT)
    await r.w.events.idle()

    [fired] = await events(r, "workflow.TimerFired")
    await brief.on_timer(fired)  # 至少一次投递：同一条再来一次
    async with r.w.storage.unit_of_work(A) as uow:  # 另一条同 topic 的定时（如补发）
        uow.events.append("workflow.TimerFired", {
            "key": BRIEF_KEY, "topic": BRIEF_TOPIC, "payload": {}, "late_by_seconds": 5.0},
            label=fired.label)
    await r.w.events.idle()

    assert len(await _briefs(r)) == 1
    assert len(await events(r, "steward.BriefComposed")) == 1
    assert len(await events(r, "steward.ReplySent")) == 1
    [timer] = await r.w.scheduler.pending(A, topic=BRIEF_TOPIC)
    assert timer.at == datetime(2026, 12, 3, tzinfo=UTC)


async def test_other_topic_ignored() -> None:
    """别的定时（提醒、跟进）到点，晨报服务不理。"""
    r = rig()
    _service(r)
    async with r.w.storage.unit_of_work(A) as uow:
        uow.events.append("workflow.TimerFired", {
            "key": "agenda.reminder.x", "topic": "agenda.reminder", "payload": {},
            "late_by_seconds": 0.0}, label=OWNER_LABEL)
    await r.w.events.idle()
    assert await events(r, "steward.BriefComposed") == []


def test_next_brief_time_respects_timezone() -> None:
    """Review Focus 5：上海 08:00 是 UTC 00:00；纽约跨夏令时前后都落在当地 08:00。"""
    eight = time(8)
    assert next_brief_at(datetime(2026, 12, 1, 0, 30, tzinfo=UTC), local_time=eight,
                         timezone="Asia/Shanghai") == datetime(2026, 12, 2, tzinfo=UTC)
    assert next_brief_at(datetime(2026, 11, 30, 23, 0, tzinfo=UTC), local_time=eight,
                         timezone="Asia/Shanghai") == datetime(2026, 12, 1, tzinfo=UTC)
    ny = "America/New_York"
    # 2027-03-14 凌晨 2 点开始夏令时：前一天 08:00 EST = 13:00Z，当天 08:00 EDT = 12:00Z
    assert next_brief_at(datetime(2027, 3, 12, 14, 0, tzinfo=UTC), local_time=eight,
                         timezone=ny) == datetime(2027, 3, 13, 13, 0, tzinfo=UTC)
    assert next_brief_at(datetime(2027, 3, 13, 14, 0, tzinfo=UTC), local_time=eight,
                         timezone=ny) == datetime(2027, 3, 14, 12, 0, tzinfo=UTC)
    assert next_brief_at(datetime(2027, 3, 14, 12, 0, tzinfo=UTC), local_time=eight,
                         timezone=ny) == datetime(2027, 3, 15, 12, 0, tzinfo=UTC)
    out = next_brief_at(datetime(2027, 3, 14, 12, 0, tzinfo=UTC), local_time=eight,
                        timezone=ny)
    assert out.tzinfo is not None


async def test_brief_template_without_model() -> None:
    """没配模型：仍送达，正文来自 brief_text 模板。"""
    r = rig()
    brief = _service(r)
    await r.w.agenda.add_commitment(A, CommitmentDue(
        "cmt_1", "给老王发报价单", datetime(2026, 12, 2, 18, tzinfo=SH), "老王"))
    r.w.model.info = UNCONFIGURED
    await brief.ensure_scheduled(A)
    await r.w.clock.advance(TO_LOCAL_EIGHT)
    await r.w.events.idle()

    [n] = r.w.notifier.delivered("own_a")
    assert n.kind == "brief"
    assert n.body.startswith("早上好。今天要紧的：\n1. ")
    assert "给老王发报价单" in n.body
    [composed] = await events(r, "steward.BriefComposed")
    assert composed.payload["outcome"] == "delivered"


async def test_settings_changed_reschedules() -> None:
    """主人改了晨报时刻：按新设置重排。"""
    r = rig()
    brief = _service(r)
    await brief.ensure_scheduled(A)
    r.w.notifier._settings = NotifySettings(time(7, 30), time(22), time(8), 3)  # noqa: SLF001
    r.w.events.on("notify.SettingsChanged", brief.on_settings_changed, name="steward.brief")
    async with r.w.storage.unit_of_work(A) as uow:
        uow.events.append("notify.SettingsChanged", {
            "brief_time": "07:30", "quiet_start": "22:00", "quiet_end": "08:00",
            "daily_limit": 3}, label=OWNER_LABEL)
    await r.w.events.idle()
    [timer] = await r.w.scheduler.pending(A, topic=BRIEF_TOPIC)
    assert timer.at == datetime(2026, 12, 1, 23, 30, tzinfo=UTC)
