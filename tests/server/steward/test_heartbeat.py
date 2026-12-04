"""管家心跳（Heartbeat）：独立定时节律、遵守静默时段、由管家模型自主选时机发问。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, time, timedelta, timezone
from typing import Any

from server.contexts.memory.api import AssertionDraft, Entity
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.heartbeat import (
    HEARTBEAT_KEY,
    HEARTBEAT_TOPIC,
    HeartbeatService,
    next_heartbeat_at,
)
from server.contexts.steward.domain.messages import Message
from server.contexts.steward.domain.onboarding import ONBOARDING_MSG_PREFIX
from server.kernel.models.ports import UsagePurpose
from server.kernel.notify import events as _notify_events  # noqa: F401 —— 登记 notify 事件
from server.kernel.notify.ports import NotifySettings
from server.kernel.scope import OWNER_LABEL, ScopeIssuer
from server.kernel.storage.ports import Storage
from tests.fakes.models import UNCONFIGURED, reply
from tests.server.steward.harness import model_reply
from tests.server.steward.turn_rig import A, Rig, answer, rig, say, turn, understand

SH = timezone(timedelta(hours=8))


class _FakePresence:
    """可控的在线状态假件。"""

    def __init__(self, *, is_online: bool = True, seen: datetime | None = None) -> None:
        self.is_online = is_online
        self.seen = seen

    async def online(self, scope: Any) -> bool:
        del scope
        return self.is_online

    async def last_seen(self, scope: Any) -> datetime | None:
        del scope
        return self.seen


def _service(
    r: Rig,
    *,
    presence: _FakePresence | None = None,
    interval_seconds: float = 2 * 3600.0,
    min_idle_seconds: float = 300.0,
    min_ask_gap_seconds: float = 4 * 3600.0,
) -> HeartbeatService:
    """接好管家心跳服务，并在事件总线上登记定时与设置变更处理器。"""
    w = r.w
    issuer: Any = w.ports[ScopeIssuer]
    storage: Any = w.ports[Storage]
    svc = HeartbeatService(
        r.docs, souls=r.souls, storage=lambda: storage, memory=lambda: w.memory,
        model=lambda: w.model, scheduler=lambda: w.scheduler, notifier=lambda: w.notifier,
        profiles=lambda: w.profiles, issuer=lambda: issuer, section=r.section,
        clock=lambda: w.clock.now,
        presence=(lambda: presence) if presence is not None else (lambda: None),
        interval_seconds=interval_seconds, min_idle_seconds=min_idle_seconds,
        min_ask_gap_seconds=min_ask_gap_seconds)
    w.events.on("workflow.TimerFired", svc.on_timer, name="steward.heartbeat")
    w.events.on("notify.SettingsChanged", svc.on_settings_changed, name="steward.heartbeat")
    return svc


def test_next_heartbeat_skips_quiet_hours() -> None:
    """落在静默时段的心跳自动顺延到静默结束时刻（跨午夜也准确）。"""
    settings = NotifySettings(
        brief_local_time=time(8, 0), quiet_start=time(22, 0),
        quiet_end=time(8, 0), daily_limit=3)
    # 21:00 + 2h = 23:00（静默中）→ 顺延到次日 08:00
    at = next_heartbeat_at(
        datetime(2026, 12, 1, 21, 0, tzinfo=SH),
        settings=settings, timezone="Asia/Shanghai", interval=timedelta(hours=2))
    assert at == datetime(2026, 12, 2, 8, 0, tzinfo=SH)
    # 14:00 + 2h = 16:00（非静默）→ 照常 16:00
    daytime = next_heartbeat_at(
        datetime(2026, 12, 1, 14, 0, tzinfo=SH),
        settings=settings, timezone="Asia/Shanghai", interval=timedelta(hours=2))
    assert daytime == datetime(2026, 12, 1, 16, 0, tzinfo=SH)


async def test_heartbeat_llm_asks_when_idle_and_picks_context() -> None:
    """心跳按自己节律醒来，带时间/在线状态/记忆/联系人请管家模型决定，发出独立消息。"""
    r = rig()
    presence = _FakePresence(is_online=True)
    hb = _service(r, presence=presence, interval_seconds=2 * 3600.0)
    await r.souls.ensure_onboarding_started(A)
    await r.w.memory.add_entity(A, Entity("ent_shi", "person", "石总", ("shi fuzhang",),
                                          OWNER_LABEL))
    await r.w.memory.record(A, AssertionDraft(
        subject="self", predicate="负责项目", value="壁仞一阶段",
        provenance="owner_said", source_kind="conversation", source_ref="m0",
        label=OWNER_LABEL))
    await say(r, "壁仞一阶段文档已经确认交付了。")
    await say(r, "已按你的确认记下壁仞一阶段文档交付。", role="butler")

    # 起点 2026-12-01 09:00Z = 上海 17:00，+2h = 19:00（非静默）
    await hb.ensure_scheduled(A)
    [timer] = await r.w.scheduler.pending(A, topic=HEARTBEAT_TOPIC)
    assert timer.key == HEARTBEAT_KEY
    assert timer.at == datetime(2026, 12, 1, 11, 0, tzinfo=UTC)

    llm_msg = (
        "下午好，趁现在空闲顺便确认一条协作习惯：以后替你对外沟通进展，"
        "你更习惯用你的名义还是以管家的名义？"
    )
    r.w.model.script = [reply(json.dumps({
        "action": "ask", "topic": "outward", "message": llm_msg,
        "next_after_hours": None,
    }, ensure_ascii=False))]

    await r.w.clock.advance(2 * 3600.0 + 1)
    await r.w.events.idle()

    assert len(r.w.model.calls) == 1
    call = r.w.model.calls[0]
    assert call.purpose is UsagePurpose.ONBOARDING
    prompt = call.request.messages[-1]["content"]
    assert "主人当前在线" in prompt and "石总" in prompt and "壁仞一阶段" in prompt

    recent = await r.docs.recent(A, limit=10)
    ob_msg = recent[-1]
    assert ob_msg.id.startswith(ONBOARDING_MSG_PREFIX)
    assert ob_msg.text == llm_msg and ob_msg.reply_to is None and ob_msg.asks_owner is True
    assert (await r.souls.profile(A)).outward_asked_at is not None

    # 下一轮主人回复自动识别为 ONBOARDING 用途
    await turn(r, "以你的名义就行", [model_reply(understand()), answer("明白。")])
    assert r.w.model.calls[1].purpose is UsagePurpose.ONBOARDING

    # 心跳已自动重排了下一次
    assert len(await r.w.scheduler.pending(A, topic=HEARTBEAT_TOPIC)) == 1


async def test_heartbeat_defer_lets_butler_pick_next_time() -> None:
    """管家模型选择 defer 并指定 next_after_hours=5：不发消息，按管家选的 5 小时后重排。"""
    r = rig()
    hb = _service(r, interval_seconds=3600.0)
    await r.souls.ensure_onboarding_started(A)
    await say(r, "先记一下", role="owner")
    await say(r, "记下了。", role="butler")
    await hb.ensure_scheduled(A)

    r.w.model.script = [reply(json.dumps({
        "action": "defer", "topic": None, "message": None, "next_after_hours": 5,
    }))]
    await r.w.clock.advance(3601.0)
    await r.w.events.idle()

    assert (await r.docs.recent(A, limit=10))[-1].text == "记下了。"
    assert (await r.souls.profile(A)).onboarding_asked == ()
    [nxt] = await r.w.scheduler.pending(A, topic=HEARTBEAT_TOPIC)
    # 09:00Z + 1h = 10:00Z（上海 18:00），+5h = 23:00（静默时段）→ 自动顺延到次日上海 08:00
    assert nxt.at == datetime(2026, 12, 2, 8, 0, tzinfo=SH)


async def test_heartbeat_already_known_marks_without_asking() -> None:
    """管家判断已有记忆覆盖该主题：直接标为已知，不发消息。"""
    r = rig()
    hb = _service(r, interval_seconds=3600.0)
    await r.souls.ensure_onboarding_started(A)
    await say(r, "记下了。", role="butler")
    await hb.ensure_scheduled(A)

    r.w.model.script = [reply(json.dumps({
        "action": "already_known", "topic": "people", "message": None,
    }))]
    await r.w.clock.advance(3601.0)
    await r.w.events.idle()

    assert (await r.docs.recent(A, limit=10))[-1].text == "记下了。"
    assert "people" in (await r.souls.profile(A)).onboarding_asked


async def test_heartbeat_restraint_guards_skip_model_calls() -> None:
    """活跃对话中、已有未答提问、冷却期内、过窗口或模型异常时：不打扰、不硬插。"""
    r = rig()
    hb = _service(r, interval_seconds=1800.0, min_idle_seconds=300.0, min_ask_gap_seconds=4 * 3600)
    await r.souls.ensure_onboarding_started(A)
    await hb.ensure_scheduled(A)

    # 1. 心跳触发前 1 分钟主人刚说完话（活跃聊天中）→ 不调模型
    await r.w.clock.advance(1740.0)
    await say(r, "还在聊", role="owner")
    await say(r, "好的。", role="butler")
    await r.w.clock.advance(61.0)
    await r.w.events.idle()
    assert r.w.model.calls == []

    # 2. 上一条管家消息已经在问主人（asks_owner=True）→ 不叠问、不调模型
    await r.docs.append_message(A.as_actor(BUTLER), Message(
        id="msg_ask_1", role="butler", text="要我发邮件吗？", at=r.w.clock.now,
        attachments=(), commission_ids=(), cards=(), label=OWNER_LABEL, n=0,
        asks_owner=True, proactive=False, reply_to=None))
    await r.w.clock.advance(1801.0)
    await r.w.events.idle()
    assert r.w.model.calls == []

    # 3. 模型未配置 → 跳过不硬插
    await say(r, "不用了", role="owner")
    await say(r, "明白。", role="butler")
    r.w.model.script = [UNCONFIGURED]
    await r.w.clock.advance(1801.0)
    await r.w.events.idle()
    assert (await r.docs.recent(A, limit=10))[-1].text == "明白。"

    # 4. 第 4 天过窗口 → 不再调模型
    calls_before = len(r.w.model.calls)
    await r.w.clock.advance(4 * 86400.0)
    await r.w.events.idle()
    assert len(r.w.model.calls) == calls_before
