"""晨报：按主人当地的晨报时刻排定，一天一份，只说一到三件，没事不发（设计稿第 5 节「晨报」，验收 8、9）。

流程（``on_timer``，只认 ``topic == "steward.brief"`` 的 ``workflow.TimerFired``）：

1. 当地日期已有晨报文档（``steward.brief``，id 是当地日期）→ 只重排下一次（至少一次投递的重投）；
2. ``UsageBudget.admit(scope, PROACTIVE)`` 不放行 → 记 ``skipped_budget``，不调模型、不通知；
3. 收候选：``AgendaApi.today``（撞车 ``conflict``，到期待办与「谁在等主人」的承诺 ``deadline``）、
   ``GovernanceApi.pending_decisions``（``decision``）、``FollowUpSource.due_candidates``
   （停滞、先放放、逾期）；某个来源抛错记 ``logger.exception``（不含内容），跳过它并在晨报文档里写明；
4. 过注意力预算，0 条 → 记 ``empty``，不通知（风险 3）；
5. 措辞：一次 ``PROACTIVE``、``tools=()`` 的模型调用，给的只有候选摘要；没配模型、服务商不可用、
   用量不放行、密钥被拒，或模型给的编号行数不对 → 用 ``brief_text`` 模板，记 INFO；
6. 写一条管家消息（``ReplySent.proactive=True``）、发 ``kind="brief"`` 的通知（静默与次数归
   ``Notifier``），跟进类候选 ``mark_nudged``，最后写晨报文档并发 ``BriefComposed``，重排明天。

晨报文档最后写，作为「今天已办」的标记：中途出错时重投会再走一遍；已推过的关注 24 小时内不再推、
已提过的跟进在冷却期里，所以再走一遍多半成 ``empty``，不会把同样几件再发一遍。

一切写入以管家执行者的作用域进行；处理器的作用域由 ``ScopeIssuer.system`` 签发。
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from server.contexts.steward.adapters.documents import PendingEvent
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.butler_messages import post_butler_message, read_payload
from server.contexts.steward.application.conflicts import conflict_candidate
from server.contexts.steward.application.followups import UNVERIFIED_LABEL, short
from server.contexts.steward.application.turn_report import FOLLOWUP_PREFIX
from server.contexts.steward.domain.attention import Candidate, urgency_for
from server.contexts.steward.domain.wording import brief_text
from server.contexts.steward.events import BriefComposed
from server.contexts.steward.proactive.rules import stable_id
from server.kernel.models.ports import (
    BudgetExceeded,
    ModelKeyRejected,
    ModelNotConfigured,
    ModelProviderUnavailable,
    ModelRequest,
    UsagePurpose,
)
from server.kernel.notify.ports import Notification
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, OwnerId
from server.kernel.workflow.events import TimerFired

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from datetime import date

    from server.contexts.agenda.api import AgendaApi, TodaySummary
    from server.contexts.governance.api import GovernanceApi
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.ports import AttentionBudget, FollowUpSource
    from server.kernel.config_sections.steward import StewardSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.models.ports import ModelGateway, UsageBudget
    from server.kernel.notify.ports import Notifier, NotifyOutcome
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

_log = logging.getLogger(__name__)

BRIEF_KEY = "steward.brief.daily"
"""晨报定时的 key：每位主人一个，再排就是改期。"""
BRIEF_TOPIC = "steward.brief"
"""晨报定时的 topic。"""
ACTOR_ID = "steward.brief"
"""处理器签发系统作用域用的执行者名。"""
NOTHING_TODAY = "今天没有要紧事"
"""没事不发时，写进晨报文档供概览显示的一句。"""
_OURS = frozenset({"owner", "butler"})
_NUMBERED = re.compile(r"^\s*\d+[.、．]\s*", re.MULTILINE)
_SYSTEM_PROMPT = (
    "你是主人的管家，要给主人写一份很短的晨报。下面每行是一件今天要紧的事，已经按轻重排好。"
    "先用一句话问候，然后逐条写成编号行（1. 2. 3.），条数与给你的完全一样、顺序不变；"
    "每条一句话，不添加没给你的事实、人名或时间，不提别的事。"
)
_FALLBACK_ERRORS = (ModelNotConfigured, ModelProviderUnavailable, BudgetExceeded,
                    ModelKeyRejected)
"""措辞时遇到这些就改用模板：晨报照发，不因模型不可用而丢。"""

Outcome = Literal["delivered", "deferred", "skipped_budget", "empty"]


def next_brief_at(now: datetime, *, local_time: time, timezone: str) -> datetime:
    """严格晚于 ``now`` 的下一个当地 ``local_time``（按 ``zoneinfo`` 算，跨夏令时也落在当地钟点）。

    按当地日期拼出时刻再比较，不在带时区的时间上加 24 小时（那样过夏令时会偏一小时）。
    比较一律换成 UTC：同一 ``tzinfo`` 的两个时间 Python 按墙上钟点比，遇到重复的钟点会错。
    """
    if now.tzinfo is None:
        raise ValueError("now 必须带时区")
    zone = ZoneInfo(timezone)
    day = now.astimezone(zone).date()
    for offset in (0, 1, 2):
        at = datetime.combine(day + timedelta(days=offset), local_time, tzinfo=zone)
        if at.astimezone(UTC) > now.astimezone(UTC):
            return at
    raise AssertionError("两天之内必有下一个当地时刻")  # 不会走到：第 1 天必然更晚


def _todo_label(source: str) -> Label:
    """待办标题的标签：主人或管家建的标主人，别的（外部来源）标 external。"""
    return OWNER_LABEL if source in _OURS else EXTERNAL_LABEL


def agenda_candidates(today: TodaySummary, *, now: datetime) -> list[Candidate]:
    """今天的概览换成候选：撞车（带挪法）、到期待办、主人答应别人的到期承诺。

    承诺的标题看不到原始标签，按 ``inferred`` 标（与跟进一致：不当主人的话、不进下一轮规划）。
    """
    events = {e.id: e for e in today.events}
    out: list[Candidate] = []
    for c in today.conflicts:
        cand = conflict_candidate(c.second_ref, c, events, timezone=today.timezone, labels=())
        if cand is not None:
            out.append(cand)
    for t in today.todos_due:
        out.append(Candidate(stable_id("concern-todo", t.id), "deadline", ref=t.id,
                             evidence_ref=None, summary=f"待办「{short(t.title)}」今天到期。",
                             urgency=urgency_for(t.due, now), label=_todo_label(t.source)))
    for p in today.commitments_due:
        local = p.due_at.astimezone(ZoneInfo(today.timezone))
        who = f"{p.counterparty}在等你：" if p.counterparty else "有人在等你："
        out.append(Candidate(
            stable_id("concern-commitment", p.id), "deadline", ref=p.id, evidence_ref=None,
            summary=f"{who}你答应的「{short(p.title)}」{local.hour}:{local.minute:02d} 到期。",
            urgency=urgency_for(p.due_at, now), label=UNVERIFIED_LABEL))
    return out


def brief_label(items: Sequence[Candidate]) -> Label:
    """整份晨报的标签：有 external 就是 external；否则有非主人的就随它；都是主人的才标主人。"""
    for c in items:
        if c.label.trust == "external":
            return c.label
    for c in items:
        if c.label != OWNER_LABEL:
            return c.label
    return OWNER_LABEL


def _numbered_lines(text: str) -> int:
    """正文里编号行的条数。"""
    return len(_NUMBERED.findall(text))


class BriefService:
    """排晨报、到点成文并投递；一位主人一天至多一份。"""

    def __init__(self, docs: StewardDocuments, *, storage: Callable[[], Storage],
                 scheduler: Callable[[], Scheduler], notifier: Callable[[], Notifier],
                 profiles: Callable[[], OwnerProfiles], budget: Callable[[], UsageBudget],
                 model: Callable[[], ModelGateway], agenda: Callable[[], AgendaApi],
                 governance: Callable[[], GovernanceApi], followups: FollowUpSource,
                 attention: AttentionBudget, issuer: Callable[[], ScopeIssuer],
                 section: StewardSection, clock: Callable[[], datetime]) -> None:
        """注入文档读写、各端口（延迟取的用函数）、跟进与注意力预算、配置段与时钟。"""
        self._docs = docs
        self._storage = storage
        self._scheduler = scheduler
        self._notifier = notifier
        self._profiles = profiles
        self._budget = budget
        self._model = model
        self._agenda = agenda
        self._governance = governance
        self._followups = followups
        self._attention = attention
        self._issuer = issuer
        self._tier = section.model_tier
        self._clock = clock

    # ---- 排定 ----

    async def _timezone(self, scope: Scope) -> str:
        """主人的时区。"""
        return (await self._profiles().profile(scope)).timezone

    async def ensure_scheduled(self, scope: Scope) -> None:
        """按主人的晨报时刻与时区排（或改期）下一份晨报。"""
        settings = await self._notifier().settings(scope)
        at = next_brief_at(self._clock(), local_time=settings.brief_local_time,
                           timezone=await self._timezone(scope))
        await self._scheduler().schedule(scope.as_actor(BUTLER), key=BRIEF_KEY, at=at,
                                         topic=BRIEF_TOPIC, payload={})

    async def ensure_all(self) -> None:
        """启动时（``on_ready``）给存储里的每位主人排好晨报；某位主人出错记日志、不挡别人。"""
        async for owner in self._storage().owners():
            try:
                scope = await self._issuer().system(owner, actor_id=ACTOR_ID)
                await self.ensure_scheduled(scope)
            except Exception:
                _log.exception("给主人 %s 排晨报失败，跳过他", owner)

    async def _system(self, envelope: EventEnvelope) -> Scope:
        """处理器的作用域：系统签发，再换成管家执行者。"""
        scope = await self._issuer().system(OwnerId(envelope.owner_id), actor_id=ACTOR_ID)
        return scope.as_actor(BUTLER)

    async def on_settings_changed(self, envelope: EventEnvelope) -> None:
        """``notify.SettingsChanged``：按改后的设置重排（时刻以 ``Notifier.settings`` 为准）。"""
        await self.ensure_scheduled(await self._system(envelope))

    # ---- 到点 ----

    async def on_timer(self, envelope: EventEnvelope) -> None:
        """``workflow.TimerFired``：晨报的定时到点就成文投递，别的 topic 不理。"""
        fired = read_payload(TimerFired, envelope)
        if fired is None or fired.topic != BRIEF_TOPIC:
            return
        scope = await self._system(envelope)
        now = self._clock()
        local_date = now.astimezone(ZoneInfo(await self._timezone(scope))).date()
        if await self._docs.brief_for(scope, local_date) is not None:
            _log.info("主人 %s 当地 %s 的晨报已经有了，只重排", envelope.owner_id, local_date)
        else:
            await self._compose(scope, local_date, now)
        await self.ensure_scheduled(scope)

    async def _compose(self, scope: Scope, local_date: date, now: datetime) -> None:
        """成文、投递并记下这一天的晨报（预算不放行、没事可说时只记结果）。"""
        brief_id = f"brief-{local_date.isoformat()}"
        verdict = await self._budget().admit(scope, UsagePurpose.PROACTIVE)
        if not verdict.allowed:
            _log.info("用量预算不放行晨报（%s），今天不发", verdict.state)
            await self._record(scope, local_date, brief_id, "skipped_budget", (),
                               extra={"budget_state": verdict.state})
            return
        candidates, skipped = await self._collect(scope, now)
        chosen = (await self._attention.apply(scope, candidates, now=now)).surfaced
        if not chosen:
            await self._record(scope, local_date, brief_id, "empty", (),
                               extra={"note": NOTHING_TODAY, "skipped_sources": skipped})
            return
        await self._deliver(scope, local_date, brief_id, chosen, skipped, now)

    async def _deliver(self, scope: Scope, local_date: date, brief_id: str,
                       chosen: Sequence[Candidate], skipped: list[str],
                       now: datetime) -> None:
        """措辞、写进对话、通知、登记提过的跟进、记下晨报。"""
        label = brief_label(chosen)
        text, worded_by = await self._word(scope, chosen, local_date)
        message = await post_butler_message(self._docs, scope, text=text, clock=self._clock,
                                            proactive=True, label=label)
        outcome = await self._notifier().notify(scope, Notification(
            kind="brief", urgency="digest", title="晨报", body=text, ref=brief_id,
            proactive=True))
        nudged = [c.stable_id for c in chosen if c.stable_id.startswith(FOLLOWUP_PREFIX)]
        if nudged:
            await self._followups.mark_nudged(scope, nudged, now)
        await self._record(scope, local_date, brief_id, _outcome_of(outcome), chosen,
                           extra={"message_id": message.id, "worded_by": worded_by,
                                  "notification_id": outcome.notification_id,
                                  "notify_status": outcome.status,
                                  "notify_reason": outcome.reason,
                                  "skipped_sources": skipped},
                           label=label)

    # ---- 收候选 ----

    async def _collect(self, scope: Scope, now: datetime) -> tuple[list[Candidate], list[str]]:
        """从事务、治理、跟进三处收候选；出错的来源跳过并交回它的名字。"""
        sources: list[tuple[str, Callable[[], Awaitable[list[Candidate]]]]] = [
            ("agenda", lambda: self._from_agenda(scope, now)),
            ("governance", lambda: self._from_governance(scope, now)),
            ("followups", lambda: self._followups.due_candidates(scope, now)),
        ]
        out: list[Candidate] = []
        skipped: list[str] = []
        for name, fetch in sources:
            try:
                out.extend(await fetch())
            except Exception:
                _log.exception("晨报取候选来源 %s 出错，这次跳过它", name)
                skipped.append(name)
        return out, skipped

    async def _from_agenda(self, scope: Scope, now: datetime) -> list[Candidate]:
        """今天的概览；概览自己报的没取到的来源记 INFO。"""
        today = await self._agenda().today(scope)
        if today.unavailable_sources:
            _log.info("今天的概览缺来源：%s", "、".join(today.unavailable_sources))
        return agenda_candidates(today, now=now)

    async def _from_governance(self, scope: Scope, now: datetime) -> list[Candidate]:
        """等主人定的事：摘要出自闸门，看不到原始标签，按 ``inferred`` 标。"""
        return [Candidate(stable_id("concern-decision", d.decision_id), "decision",
                          ref=d.decision_id, evidence_ref=d.commission_id,
                          summary=f"等你定：{short(d.summary)}", urgency=0.9,
                          label=UNVERIFIED_LABEL)
                for d in await self._governance().pending_decisions(scope)]

    # ---- 措辞 ----

    async def _word(self, scope: Scope, items: Sequence[Candidate],
                    local_date: date) -> tuple[str, Literal["model", "template"]]:
        """一次 ``PROACTIVE``、不带工具的模型调用把候选写顺；不可用或不合格时用模板。"""
        listing = "\n".join(f"{i}. {c.summary}" for i, c in enumerate(items, start=1))
        labels = tuple(dict.fromkeys(c.label for c in items))
        request = ModelRequest(tier=self._tier, tools=(), input_labels=labels, messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": listing}])
        try:
            resp = await self._model().complete(scope, request,
                                                purpose=UsagePurpose.PROACTIVE)
        except _FALLBACK_ERRORS as exc:
            _log.info("晨报措辞的模型调用不可用（%s），改用模板", type(exc).__name__)
            return brief_text(items, local_date=local_date), "template"
        text = resp.text.strip()
        if _numbered_lines(text) != len(items):
            _log.info("模型写的晨报编号行 %d 条、应为 %d 条，改用模板",
                      _numbered_lines(text), len(items))
            return brief_text(items, local_date=local_date), "template"
        return text, "model"

    # ---- 记下 ----

    async def _record(self, scope: Scope, local_date: date, brief_id: str, outcome: Outcome,
                      items: Sequence[Candidate], *, extra: dict[str, Any],
                      label: Label = OWNER_LABEL) -> None:
        """写这一天的晨报文档并在同一事务里发 ``BriefComposed``。"""
        refs = [c.stable_id for c in items]
        event = BriefComposed(brief_id=brief_id, item_refs=refs, outcome=outcome)
        body = {"brief_id": brief_id, "outcome": outcome, "item_refs": refs, **extra}
        await self._docs.put_brief(
            scope.as_actor(BUTLER), local_date, body, label=label,
            events=[PendingEvent("steward.BriefComposed", event.model_dump())])


def _outcome_of(outcome: NotifyOutcome) -> Outcome:
    """通知去向换成晨报结果；被丢弃（事件里没有这一档）记 WARNING、按 ``deferred`` 记，原状态存文档。"""
    if outcome.status == "delivered":
        return "delivered"
    if outcome.status == "dropped":
        _log.warning("晨报通知被丢弃（%s），按 deferred 记，原状态见晨报文档", outcome.reason)
    return "deferred"
