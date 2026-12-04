"""管家心跳（Heartbeat）：按管家自己的节律定期醒来巡检，自主选时机向主人发起基础了解。

与「逐轮回应主人的话」彻底解耦：

1. **排定与节律**：每位主人一个持久定时（``workflow.TimerFired``，``topic="steward.heartbeat"``），
   默认每 2 小时一次；算下一次时刻时若落在主人的静默时段（``NotifySettings.in_quiet_hours``），
   直接顺延到静默结束时刻，绝不在深夜打扰。主人发第一条消息、服务启动（``on_ready``）或修改
   通知设置（``notify.SettingsChanged``）时确保排好。
2. **零成本前置过滤**：到点醒来先在本地判断，不需要思考就不调模型、不花 token：
   - 仍在静默时段 → 跳过并重排到静默结束；
   - 不在头几天窗口内或基础主题都已了解 → 跳过并重排；
   - 主人刚刚在活跃聊天（距最后一条消息不足 ``min_idle_seconds``）、或上一条管家消息已在等主人
     回复、或距上次基础问询不足 ``min_ask_gap_seconds`` → 跳过并重排，绝不打断或连环追问。
3. **管家模型自主决策**（``UsagePurpose.ONBOARDING``，带魂与名字、当前当地时刻、在线/最近活跃状态、
   最近可信对话、已有可信记忆与联系人、剩余未了解主题）：
   - ``ask``：管家认为现在是好时机，先自然说明背景/来意再温和提问，另起一条独立消息发出并登记主题；
   - ``already_known``：已有记忆或对话已明确涵盖某主题，标为已知，不打扰主人；
   - ``defer``：此刻不适合发问，可自选 ``next_after_hours``（1–24 小时）决定下次何时再看。

模型不可用、超预算或输出不合格时只记日志，**绝不硬插入**任何模板消息。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, ValidationError

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.butler_messages import post_butler_message, read_payload
from server.contexts.steward.application.planner import (
    memory_from_assertions,
    recent_from_messages,
)
from server.contexts.steward.domain.onboarding import (
    ONBOARDING_MSG_PREFIX,
    QUESTIONS,
    in_window,
    remaining_questions,
)
from server.contexts.steward.domain.soul import system_prompt as soul_system_prompt
from server.contexts.steward.proactive.rules import stable_id
from server.kernel.errors import PlatformError
from server.kernel.models.ports import (
    BudgetExceeded,
    ModelKeyRejected,
    ModelNotConfigured,
    ModelProviderUnavailable,
    ModelRequest,
    UsagePurpose,
)
from server.kernel.scope import OWNER_LABEL, OwnerId, OwnerInactive
from server.kernel.workflow.events import TimerFired

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.memory.api import Entity, MemoryApi
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.soul_service import SoulService
    from server.contexts.steward.domain.messages import Message
    from server.kernel.config_sections.steward import StewardSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import PresenceTracker
    from server.kernel.models.ports import ModelGateway
    from server.kernel.notify.ports import Notifier, NotifySettings
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

_log = logging.getLogger(__name__)

HEARTBEAT_KEY = "steward.heartbeat"
"""管家心跳定时的 key：每位主人一个，重排即改期。"""
HEARTBEAT_TOPIC = "steward.heartbeat"
"""管家心跳定时的 topic。"""
ACTOR_ID = "steward.heartbeat"
"""事件处理器签发系统作用域用的执行者名。"""
DEFAULT_INTERVAL_SECONDS = 2 * 3600.0
"""缺省心跳间隔：2 小时。"""
DEFAULT_MIN_IDLE_SECONDS = 300.0
"""对话静默至少 5 分钟后才在心跳里考虑发问，避免打断正在进行的交流。"""
DEFAULT_MIN_ASK_GAP_SECONDS = 4 * 3600.0
"""两次基础问询之间至少间隔 4 小时，保持克制。"""
_MIN_DEFER_HOURS = 1.0
_MAX_DEFER_HOURS = 24.0

_TRUSTED = frozenset({"owner", "verified"})
_RECENT_LIMIT = 10
_MEMORY_LIMIT = 20
_MODEL_SKIP_ERRORS = (
    ModelNotConfigured,
    ModelProviderUnavailable,
    BudgetExceeded,
    ModelKeyRejected,
    PlatformError,
)

_HEARTBEAT_RULES = (
    "现在是你的定时自检心跳（不是在回复主人刚发的消息）。\n"
    "请结合当前当地时刻、主人是否在线、最近的对话氛围、你已掌握的记忆与联系人，以及尚未了解的基础主题，"
    "自主决定三件事之一：\n"
    "1. action=\"ask\"：现在是合适且不打扰的时机，适合另起一条独立消息。"
    "请先用自然得体的话交代上下文与来意（比如打声招呼、说明为什么想趁空补一下基础背景），"
    "再温和地只问一个未了解的主题；要结合你已有的认知，绝不生硬照搬问卷。\n"
    "2. action=\"already_known\"：从已有记忆、联系人或过往对话里，你已经明确知道某个主题的答案，"
    "无需再问；把该主题标为已知，不发消息。\n"
    "3. action=\"defer\"：现在时机还不合适（比如主人刚忙完、暂不在线、或稍晚更自然），"
    "先不发消息也不标记任何主题，并可在 next_after_hours 里指定几小时后再看（1–24，可为 null）。\n"
    "只输出一个 JSON 对象，不要加 Markdown 代码块或任何多余文字：\n"
    "{\"action\": \"ask\" | \"already_known\" | \"defer\", "
    "\"topic\": \"<主题 key 或 null>\", "
    "\"message\": \"<给主人的完整独立消息，仅 action=ask 时必填，否则 null>\", "
    "\"next_after_hours\": <数字或 null>}"
)


class _Decision(BaseModel):
    """管家心跳的模型决策。"""

    model_config = ConfigDict(extra="ignore")

    action: Literal["ask", "already_known", "defer"]
    topic: str | None = None
    message: str | None = None
    next_after_hours: float | None = None


def next_heartbeat_at(
    now: datetime,
    *,
    settings: NotifySettings,
    timezone: str,
    interval: timedelta,
) -> datetime:
    """算出下一次心跳时刻：默认 ``now + interval``，若落在静默时段则顺延到静默结束。"""
    if now.tzinfo is None:
        raise ValueError("now 必须带时区")
    zone = ZoneInfo(timezone)
    candidate = (now + interval).astimezone(zone)
    if not settings.in_quiet_hours(candidate.timetz().replace(tzinfo=None)):
        return candidate
    day = candidate.date()
    for offset in (0, 1, 2):
        wake = datetime.combine(day + timedelta(days=offset), settings.quiet_end, tzinfo=zone)
        if wake.astimezone(UTC) > candidate.astimezone(UTC):
            return wake
    return candidate


def _strip_code_fence(raw: str) -> str:
    """去掉模型偶尔包裹在 JSON 外面的 ```json ... ``` 围栏。"""
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            return "\n".join(lines[1:-1]).strip()
    return text


def _parse_decision(raw: str) -> _Decision | None:
    """把模型输出解析成决策；不是合法 JSON 或字段不对交回 None。"""
    try:
        data = json.loads(_strip_code_fence(raw))
        return _Decision.model_validate(data)
    except (ValueError, ValidationError):
        return None


def _trusted_entities(entities: list[Entity]) -> list[Entity]:
    """只给模型看可信且非 secret 的实体，遵守 CaMeL 隔离。"""
    return [e for e in entities
            if e.label.trust in _TRUSTED and e.label.sensitivity != "secret"]


def _has_unanswered_ask(messages: list[Message]) -> bool:
    """对话末尾是否已有管家发出、主人尚未回复的提问或基础问询。"""
    for m in reversed(messages):
        if m.role == "owner":
            return False
        if (m.asks_owner or m.id.startswith(ONBOARDING_MSG_PREFIX)
                or any(q in m.text for _, q in QUESTIONS)):
            return True
    return False


def _recent_onboarding_ask(messages: list[Message], now: datetime, *, min_gap: timedelta) -> bool:
    """距最近一次基础问询是否还在冷却间隔内。"""
    for m in reversed(messages):
        if m.role == "butler" and m.id.startswith(ONBOARDING_MSG_PREFIX):
            return now.astimezone(UTC) - m.at.astimezone(UTC) < min_gap
    return False


class HeartbeatService:
    """管家自己的定时心跳：按节律巡检、遵守静默时段，由管家模型自己挑时机发问。"""

    def __init__(
        self,
        docs: StewardDocuments,
        *,
        souls: SoulService,
        storage: Callable[[], Storage],
        memory: Callable[[], MemoryApi],
        model: Callable[[], ModelGateway],
        scheduler: Callable[[], Scheduler],
        notifier: Callable[[], Notifier],
        profiles: Callable[[], OwnerProfiles],
        issuer: Callable[[], ScopeIssuer],
        section: StewardSection,
        clock: Callable[[], datetime],
        presence: Callable[[], PresenceTracker | None] = lambda: None,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        min_idle_seconds: float = DEFAULT_MIN_IDLE_SECONDS,
        min_ask_gap_seconds: float = DEFAULT_MIN_ASK_GAP_SECONDS,
    ) -> None:
        """注入各端口与节律参数（均可在测试中覆盖）。"""
        self._docs = docs
        self._souls = souls
        self._storage = storage
        self._memory = memory
        self._model = model
        self._scheduler = scheduler
        self._notifier = notifier
        self._profiles = profiles
        self._issuer = issuer
        self._presence = presence
        self._days = section.onboarding_days
        self._tier = section.model_tier
        self._clock = clock
        self._interval = timedelta(seconds=interval_seconds)
        self._min_idle = timedelta(seconds=min_idle_seconds)
        self._min_ask_gap = timedelta(seconds=min_ask_gap_seconds)

    async def _timezone(self, scope: Scope) -> str:
        """主人的时区。"""
        return (await self._profiles().profile(scope)).timezone

    async def _butler_scope(self, owner_id: str) -> Scope | None:
        """为事件处理器签发管家作用域；主人不是 active 时跳过。"""
        try:
            system = await self._issuer().system(OwnerId(owner_id), actor_id=ACTOR_ID)
        except OwnerInactive:
            return None
        return system.as_actor(BUTLER)

    # ---- 排定 ----

    async def ensure_scheduled(
        self, scope: Scope, *, after: timedelta | None = None, force: bool = False,
    ) -> None:
        """确保这位主人有一个心跳定时；``force=False`` 且已有未触发定时时不动它。"""
        butler = scope.as_actor(BUTLER)
        if not force and await self._scheduler().pending(butler, topic=HEARTBEAT_TOPIC):
            return
        settings = await self._notifier().settings(butler)
        tz = await self._timezone(butler)
        at = next_heartbeat_at(
            self._clock(), settings=settings, timezone=tz,
            interval=after if after is not None else self._interval)
        await self._scheduler().schedule(
            butler, key=HEARTBEAT_KEY, at=at, topic=HEARTBEAT_TOPIC, payload={})

    async def ensure_all(self) -> None:
        """启动时（``on_ready``）为存储里的每位主人确保排好心跳；单人出错不挡别人。"""
        async for owner in self._storage().owners():
            try:
                scope = await self._issuer().system(owner, actor_id=ACTOR_ID)
                await self.ensure_scheduled(scope)
            except OwnerInactive:
                continue
            except Exception:
                _log.exception("给主人 %s 排管家心跳失败，跳过他", owner)

    async def on_settings_changed(self, envelope: EventEnvelope) -> None:
        """``notify.SettingsChanged``：静默时段改了就重排下一次心跳。"""
        scope = await self._butler_scope(envelope.owner_id)
        if scope is None:
            return
        await self.ensure_scheduled(scope, force=True)

    # ---- 心跳醒来 ----

    async def on_timer(self, envelope: EventEnvelope) -> None:
        """``workflow.TimerFired``：只认 ``HEARTBEAT_TOPIC``；醒来巡检后总重排下一次。"""
        fired = read_payload(TimerFired, envelope)
        if fired is None or fired.topic != HEARTBEAT_TOPIC:
            return
        scope = await self._butler_scope(envelope.owner_id)
        if scope is None:
            return
        custom_after: timedelta | None = None
        try:
            custom_after = await self._beat(scope)
        finally:
            await self.ensure_scheduled(scope, after=custom_after, force=True)

    async def _beat(self, scope: Scope) -> timedelta | None:
        """执行一次心跳检查；若管家自主选了下次检查间隔则交回它，否则用默认间隔。"""
        now = self._clock()
        tz = await self._timezone(scope)
        settings = await self._notifier().settings(scope)
        local_now = now.astimezone(ZoneInfo(tz))
        if settings.in_quiet_hours(local_now.timetz().replace(tzinfo=None)):
            return None
        profile = await self._souls.profile(scope)
        if not in_window(profile.onboarding_started_at, now, days=self._days):
            return None
        topics = remaining_questions(profile.onboarding_asked,
                                     outward_asked=profile.outward_asked_at is not None)
        if not topics:
            return None
        recent = await self._docs.recent(scope, limit=_RECENT_LIMIT)
        if recent and now.astimezone(UTC) - recent[-1].at.astimezone(UTC) < self._min_idle:
            return None
        if _has_unanswered_ask(recent) or _recent_onboarding_ask(
                recent, now, min_gap=self._min_ask_gap):
            return None
        return await self._decide_onboarding(scope, profile.name, recent, topics, local_now)

    async def _decide_onboarding(
        self,
        scope: Scope,
        butler_name: str | None,
        recent: list[Message],
        topics: list[tuple[str, str, str]],
        local_now: datetime,
    ) -> timedelta | None:
        """请管家模型结合当前时间、在线状态、对话与记忆自主决策。"""
        request = await self._build_request(scope, butler_name, recent, topics, local_now)
        try:
            resp = await self._model().complete(scope, request, purpose=UsagePurpose.ONBOARDING)
        except _MODEL_SKIP_ERRORS as exc:
            _log.info("管家心跳模型调用跳过（%s）", type(exc).__name__)
            return None
        decision = _parse_decision(resp.text)
        if decision is None:
            _log.warning("管家心跳模型输出不是合法决策 JSON，跳过不发")
            return None
        if decision.action == "defer":
            return self._clamped_defer(decision.next_after_hours)
        valid_keys = {key for key, _, _ in topics}
        if decision.topic not in valid_keys:
            _log.warning("管家心跳模型选了不在剩余清单里的主题 %r，跳过", decision.topic)
            return None
        if decision.action == "already_known":
            await self._souls.mark_asked(scope, decision.topic)
            return None
        text = (decision.message or "").strip()
        if not text:
            _log.warning("管家心跳模型选择 ask 但消息为空，跳过")
            return None
        await self._souls.mark_asked(scope, decision.topic)
        slot = f"{local_now.date().isoformat()}:{decision.topic}"
        msg_id = f"{ONBOARDING_MSG_PREFIX}{stable_id('hb', slot)}"
        await post_butler_message(
            self._docs, scope, text=text, clock=self._clock,
            proactive=False, asks_owner=True, message_id=msg_id)
        return self._clamped_defer(decision.next_after_hours)

    @staticmethod
    def _clamped_defer(hours: float | None) -> timedelta | None:
        """把模型自选的下次检查间隔收在 1–24 小时内；没给或不合法返回 None（走默认）。"""
        if hours is None or hours <= 0:
            return None
        clamped = max(_MIN_DEFER_HOURS, min(_MAX_DEFER_HOURS, float(hours)))
        return timedelta(hours=clamped)

    async def _build_request(
        self,
        scope: Scope,
        butler_name: str | None,
        recent: list[Message],
        topics: list[tuple[str, str, str]],
        local_now: datetime,
    ) -> ModelRequest:
        """组装给管家模型看的可信上下文：魂、当前时刻与在线状态、对话、可信记忆与实体、剩余主题。"""
        soul = await self._souls.soul(scope)
        memory = self._memory()
        self_facts = await memory.find(scope, subject="self", limit=_MEMORY_LIMIT)
        prefs = await memory.preferences(scope)
        assertions = list({a.id: a for a in [*self_facts, *prefs]}.values())
        trusted_facts = memory_from_assertions(assertions)
        entities = _trusted_entities(await memory.entities(scope, limit=_MEMORY_LIMIT))
        trusted_msgs = recent_from_messages(recent)
        labels: list[Label] = [OWNER_LABEL]
        labels.extend(m.label for m in recent
                      if m.label.trust in _TRUSTED and m.label.sensitivity != "secret")
        labels.extend(a.label for a in assertions
                      if a.state == "active" and a.label.trust in _TRUSTED
                      and a.label.sensitivity != "secret")
        labels.extend(e.label for e in entities)
        presence_line = await self._presence_summary(scope, local_now)
        lines: list[str] = [
            f"当前主人本地时间：{local_now.strftime('%Y-%m-%d %H:%M')}（{presence_line}）",
            "尚未了解的基础主题（至多挑一个，或判断已了解/另选时间）：",
        ]
        for key, ref_q, goal in topics:
            lines.append(f"- key={key}｜目的：{goal}｜参考问题：{ref_q}")
        if trusted_facts:
            lines.append("\n已掌握的主人记忆：")
            lines.extend(f"- {fact}" for _, fact in trusted_facts)
        if entities:
            lines.append("\n已记录的联系人与实体：")
            for e in entities:
                alias = f"（别名：{'、'.join(e.aliases)}）" if e.aliases else ""
                lines.append(f"- [{e.kind}] {e.name}{alias}")
        messages: list[dict[str, str]] = [
            {"role": "system",
             "content": soul_system_prompt(soul.text, butler_name, rules=_HEARTBEAT_RULES)},
        ]
        for role, content in trusted_msgs:
            messages.append({"role": "user" if role == "owner" else "assistant",
                             "content": content})
        messages.append({"role": "user", "content": "\n".join(lines)})
        return ModelRequest(
            tier=self._tier, tools=(),
            input_labels=tuple(dict.fromkeys(labels)),
            messages=messages)

    async def _presence_summary(self, scope: Scope, local_now: datetime) -> str:
        """主人的在线/最近活跃摘要，帮管家判断此刻是否合适发问。"""
        tracker = self._presence()
        if tracker is None:
            return "在线状态未知"
        if await tracker.online(scope):
            return "主人当前在线"
        seen = await tracker.last_seen(scope)
        if seen is None:
            return "主人当前离线"
        gap = local_now.astimezone(UTC) - seen.astimezone(UTC)
        minutes = max(0, int(gap.total_seconds() // 60))
        return f"主人当前离线，上次活跃约 {minutes} 分钟前"
