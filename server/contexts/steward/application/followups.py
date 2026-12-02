"""跟进：停滞、先放放、委托逾期与主人承诺的到期（设计稿第 5 节「跟进」，验收 10）。

- ``due_candidates``：开着的委托超过 ``stall_days`` 没推进 → ``stall`` 候选（跟进文档 id
  ``stable_id("fu-stall", 委托 id)``，第一次发现时建档，主人可在「更多」里推后或取消）；
  在办或推后（``active``/``snoozed``）且到点的先放放 → 候选（推后的过了新的下次时间照样提）。
  都受 ``may_nudge`` 的冷却约束。
- ``mark_nudged``：回复或晨报真说出口之后登记 ``nudged_at`` 并发 ``FollowUpNudged``；先放放的提过
  就了结（``done``），推后的停滞跟进回到 ``active``。
- 逾期与承诺的跟进当场说过就存成 ``done``，不再每个冷却期冒出来一次。
- 标签：跟进带着自己的标签（理由里用到的数据），候选随它，改写时原样带着，不换成主人的。
- ``park``：规划工具 ``follow_up_later`` 的落地。
- 事件处理器：``steward.CommissionOverdue`` 与 ``agenda.CommitmentDue``（主人答应别人的）当场在
  对话里说一句并通知（``proactive=False``，不占每天三次）；同一（委托，修订）或（承诺，阶段）只处理
  一次。``agenda.EventScheduled`` 带撞车、且不是管家本轮自己建的 → 进注意力预算，推出来的发
  ``kind="concern"`` 的主动通知（次数与静默时段由 ``Notifier`` 判）。

跟进、消息与事件一律以管家执行者的作用域写；处理器用 ``ScopeIssuer.system`` 签发的作用域。
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.agenda.events import CommitmentDue, EventScheduled
from server.contexts.steward.adapters.documents import PendingEvent
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.butler_messages import post_butler_message, read_payload
from server.contexts.steward.application.conflicts import conflict_candidates, local_clock
from server.contexts.steward.commission.events import CommissionOverdue
from server.contexts.steward.domain.attention import Candidate
from server.contexts.steward.domain.followups import (
    LIVE_STATES,
    FollowUp,
    is_stalled,
    may_nudge,
)
from server.contexts.steward.domain.labels import seen_label
from server.contexts.steward.domain.wording import followup_text
from server.contexts.steward.events import FollowUpNudged
from server.contexts.steward.proactive.rules import stable_id
from server.kernel.notify.ports import Notification
from server.kernel.scope import OWNER_LABEL, Label, OwnerId

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.ports import AttentionBudget
    from server.contexts.steward.commission.api import Commission, CommissionApi
    from server.contexts.steward.domain.attention import ConcernKind
    from server.kernel.config_sections.steward import StewardSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer

_log = logging.getLogger(__name__)

ACTOR_ID = "steward.followups"
"""事件处理器签发系统作用域用的执行者名。"""
_BRIEF_MAX = 40
_KIND_OF: dict[str, ConcernKind] = {"stall": "stall", "parked": "stall", "overdue": "deadline", "commitment": "deadline"}
"""跟进种类 → 候选种类。"""


def short(text: str) -> str:
    """摘要用的短标题：超过 40 字截断加「…」。"""
    return text if len(text) <= _BRIEF_MAX else text[:_BRIEF_MAX - 1] + "…"


def _candidate(f: FollowUp) -> Candidate:
    """一条跟进换成候选：到期类紧迫 1.0，停滞与先放放 0.5。"""
    kind = _KIND_OF[f.kind]
    urgency = 1.0 if kind == "deadline" else 0.5
    return Candidate(f.id, kind, ref=f.ref, evidence_ref=None,
                     summary=followup_text(f), urgency=urgency, label=f.label)


class FollowUps:
    """实现 ``FollowUpSource``，外加先放放与三个事件处理器。"""

    def __init__(self, docs: StewardDocuments, *, commission: Callable[[], CommissionApi],
                 agenda: Callable[[], AgendaApi], notifier: Callable[[], Notifier],
                 attention: AttentionBudget, issuer: Callable[[], ScopeIssuer],
                 profiles: Callable[[], OwnerProfiles], section: StewardSection,
                 clock: Callable[[], datetime]) -> None:
        """注入各端口（延迟取的用函数）、注意力预算、配置段与时钟。"""
        self._docs = docs
        self._commission = commission
        self._agenda = agenda
        self._notifier = notifier
        self._attention = attention
        self._issuer = issuer
        self._profiles = profiles
        self._stall = section.stall_days
        self._cooldown = section.nudge_cooldown_days
        self._clock = clock

    # ---- FollowUpSource ----

    async def due_candidates(self, scope: Scope, now: datetime) -> list[Candidate]:
        """到 ``now`` 为止该提的跟进（停滞的委托与到点的跟进），过了冷却期的才算。"""
        out: list[Candidate] = []
        for c in await self._commission().open_commissions(scope):
            if is_stalled(c.updated_at, now, stall_days=self._stall):
                f = await self._stall_followup(scope, c)
                if may_nudge(f, now, cooldown_days=self._cooldown):
                    out.append(_candidate(f))
        for f in await self._docs.followups(scope, states=LIVE_STATES):
            if f.kind != "stall" and may_nudge(f, now, cooldown_days=self._cooldown):
                out.append(_candidate(f))
        return out

    async def _stall_followup(self, scope: Scope, c: Commission) -> FollowUp:
        """停滞委托的跟进文档；第一次发现时建档（之后主人可推后、取消）。"""
        fid = stable_id("fu-stall", c.id)
        found = await self._docs.get_followup(scope, fid)
        if found is not None:
            return found
        f = FollowUp(fid, "stall", c.id,
                     f"「{short(c.brief)}」{self._stall} 天多没动静了，要不要我去问问进展？",
                     c.updated_at + timedelta(days=self._stall), None, "active", OWNER_LABEL)
        await self._docs.put_followup(scope.as_actor(BUTLER), f)
        return f

    async def mark_nudged(self, scope: Scope, ids: Sequence[str], now: datetime) -> None:
        """登记这些跟进在 ``now`` 提过了，各发一条 ``FollowUpNudged``；不认识的 id 记 WARNING。

        先放放的提过就了结；推后的（停滞）回到在办，之后按冷却期再提。标签原样带着。
        """
        butler = scope.as_actor(BUTLER)
        for fid in ids:
            f = await self._docs.get_followup(butler, fid)
            if f is None:
                _log.warning("要登记提过的跟进 %s 不存在", fid)
                continue
            nudged = FollowUpNudged(followup_id=f.id, ref=f.ref)
            after = replace(f, nudged_at=now, state="done") if f.kind == "parked" \
                else replace(f, nudged_at=now, state="active")
            await self._docs.put_followup(
                butler, after,
                events=[PendingEvent("steward.FollowUpNudged", nudged.model_dump())])

    async def park(self, scope: Scope, *, ref: str, reason: str, days: int,
                   label: Label = OWNER_LABEL) -> FollowUp:
        """先放放：``days`` 天后再提；同一 ``ref`` 再放一次就改成新的时间与理由。"""
        f = FollowUp(stable_id("fu-park", ref), "parked", ref, reason,
                     self._clock() + timedelta(days=days), None, "active", label)
        await self._docs.put_followup(scope.as_actor(BUTLER), f)
        return f

    # ---- 事件处理器 ----

    async def _system(self, envelope: EventEnvelope) -> Scope:
        """处理器的作用域：系统签发，再换成管家执行者。"""
        scope = await self._issuer().system(OwnerId(envelope.owner_id), actor_id=ACTOR_ID)
        return scope.as_actor(BUTLER)

    async def on_commission_overdue(self, envelope: EventEnvelope) -> None:
        """委托过了预期时间还没下一步：说一句、通知（不算主动），同一修订只说一次。"""
        p = read_payload(CommissionOverdue, envelope)
        if p is None:
            return
        scope = await self._system(envelope)
        fid = stable_id("fu-overdue", p.commission_id, p.revision)
        if await self._docs.get_followup(scope, fid) is not None:
            return
        c = await self._commission().get(scope, p.commission_id)
        if c is None or c.state == "closed":
            _log.info("逾期的委托 %s 已收口或不存在，不再提", p.commission_id)
            return
        now = self._clock()
        f = FollowUp(fid, "overdue", c.id,
                     f"「{short(c.brief)}」到了预期的时间还没有下一步，我在盯着。",
                     now, now, "done", OWNER_LABEL)
        await self._announce(scope, f, title="委托逾期", commission_ids=(c.id,))

    async def on_commitment_due(self, envelope: EventEnvelope) -> None:
        """主人答应别人的事快到期或到期：说一句、通知（不算主动），同一（承诺，阶段）只说一次。"""
        p = read_payload(CommitmentDue, envelope)
        if p is None or p.direction != "owner_promised":
            return
        scope = await self._system(envelope)
        fid = stable_id("fu-commitment", p.commitment_id, p.phase)
        if await self._docs.get_followup(scope, fid) is not None:
            return
        try:
            due = datetime.fromisoformat(p.due_at)
        except ValueError:
            _log.warning("承诺 %s 的到期时间不是 ISO 时间，跳过", p.commitment_id)
            return
        title, title_label = await self._commitment_title(scope, p.commitment_id)
        timezone = (await self._profiles().profile(scope)).timezone
        local = due.astimezone(ZoneInfo(timezone))
        when = f"{local.month}月{local.day}日 {local_clock(due, timezone)}"
        what = f"你答应的「{short(title)}」" if title else "你答应别人的一件事"
        tail = f"{when} 到期，别忘了。" if p.phase == "before" else f"到期了（{when}）。"
        now = self._clock()
        f = FollowUp(fid, "commitment", p.commitment_id, what + tail, now, now, "done",
                     seen_label(title_label) if title else OWNER_LABEL)
        await self._announce(scope, f, title="承诺到期", commission_ids=())

    async def _commitment_title(self, scope: Scope,
                                commitment_id: str) -> tuple[str | None, Label | None]:
        """从今天的概览里找承诺的标题与它存着的标签；找不到记 INFO 交回 ``(None, None)``
        （话里就不带标题）。标签没交回时也是 None，调用方按 ``seen_label`` 降级。"""
        today = await self._agenda().today(scope)
        for c in today.commitments_due:
            if c.id == commitment_id:
                return c.title, c.label
        _log.info("今天的概览里没有承诺 %s，跟进的话里不带标题", commitment_id)
        return None, None

    async def _announce(self, scope: Scope, f: FollowUp, *, title: str,
                        commission_ids: Sequence[str]) -> None:
        """在对话里说一句、通知主人（不算主动），最后存跟进（``done``）作「已处理」的标记。

        顺序是消息 → 通知 → 跟进：中途失败时重投会再说一遍，而不是一句都没说。
        """
        text = followup_text(f)
        await post_butler_message(self._docs, scope, text=text, clock=self._clock,
                                  proactive=False, commission_ids=commission_ids, label=f.label)
        await self._notifier().notify(scope, Notification(
            kind="follow_up", urgency="digest", title=title, body=text, ref=f.ref,
            proactive=False))
        await self._docs.put_followup(scope, f)

    async def on_event_scheduled(self, envelope: EventEnvelope) -> None:
        """排下的日程带撞车、且不是管家自己建的：进注意力预算，推出来的发主动通知。"""
        p = read_payload(EventScheduled, envelope)
        if p is None or not p.conflicts or envelope.actor.kind == "butler":
            return
        try:
            start, end = datetime.fromisoformat(p.start), datetime.fromisoformat(p.end)
        except ValueError:
            _log.warning("日程 %s 的起止不是 ISO 时间，跳过", p.event_id)
            return
        scope = await self._system(envelope)
        timezone = (await self._profiles().profile(scope)).timezone
        cands = await conflict_candidates(self._agenda(), scope, event_id=p.event_id,
                                          start=start, end=end, timezone=timezone)
        if not cands:
            return
        chosen = await self._attention.apply(scope, cands, now=self._clock())
        for c in chosen.surfaced:
            await self._notifier().notify(scope, Notification(
                kind="concern", urgency="digest", title="日程撞车", body=c.summary,
                ref=p.event_id, proactive=True))
