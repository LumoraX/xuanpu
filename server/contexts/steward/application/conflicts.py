"""撞车：一条日程排下或改动之后，找出牵涉它的撞车，换成带挪法的候选（验收 7）。

撞车以 L4 的 ``AgendaApi.conflicts`` 为准（不另写一份算法）；另一条的标题与当地开始时间由
``AgendaApi.list_events`` 取，时间按主人的时区写（如「8:30」）。

标签：``source`` 是随手填的字段，不能据它判定可信度（管家拿外来值建的日程照样写 ``butler``）。
两条日程的标题都用 ``AgendaApi`` 交回的存着的标签（``CalendarEvent.label``）；没交回（``None``）
的按 ``UNVERIFIED_LABEL``（``inferred``）降级（``seen_label``）。本轮刚建或刚改的那条再并上建它时
用到的数据的标签（``labels``）；整条摘要取全部合并后最严的（``join_labels``）。
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.steward.domain.attention import Candidate
from server.contexts.steward.domain.labels import join_labels, seen_label
from server.contexts.steward.domain.wording import conflict_sentence
from server.contexts.steward.proactive.rules import stable_id

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi, CalendarEvent, Conflict
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)

_WINDOW = timedelta(days=1)
"""找撞车时前后各放宽一天。"""


def local_clock(at: datetime, timezone: str) -> str:
    """主人当地的钟点，如「8:30」「14:05」。"""
    local = at.astimezone(ZoneInfo(timezone))
    return f"{local.hour}:{local.minute:02d}"


def _label(labels: Sequence[Label], mine: CalendarEvent, other: CalendarEvent) -> Label:
    """摘要的标签：这条日程建它时的标签，合上两条日程存着的标签（没交回的按 ``inferred``）。"""
    return join_labels([*labels, seen_label(mine.label), seen_label(other.label)])


def conflict_candidate(event_id: str, c: Conflict, events: dict[str, CalendarEvent], *,
                       timezone: str, labels: Sequence[Label]) -> Candidate | None:
    """一处撞车换成候选；两条里有一条读不到就记 WARNING 交回 None。"""
    other_id = c.second_ref if c.first_ref == event_id else c.first_ref
    mine, other = events.get(event_id), events.get(other_id)
    if mine is None or other is None:
        _log.warning("撞车 %s/%s 里有日程读不到，这处不说", event_id, other_id)
        return None
    sentence = conflict_sentence(other_title=other.title,
                                 other_start=local_clock(other.start, timezone), kind=c.kind)
    return Candidate(stable_id("concern-conflict", *sorted((event_id, other_id))), "conflict",
                     ref=event_id, evidence_ref=other_id, summary=f"「{mine.title}」{sentence}",
                     urgency=1.0, label=_label(labels, mine, other))


async def conflict_candidates(agenda: AgendaApi, scope: Scope, *, event_id: str,
                              start: datetime, end: datetime, timezone: str,
                              labels: Sequence[Label] = ()) -> list[Candidate]:
    """牵涉 ``event_id`` 的撞车（前后各放宽一天找），每处一条 ``kind="conflict"`` 的候选。

    ``labels`` 是建或改这条日程时用到的数据的标签（见模块文档：整条摘要不会标主人）。
    """
    lo, hi = start - _WINDOW, end + _WINDOW
    found = [c for c in await agenda.conflicts(scope, lo, hi)
             if event_id in (c.first_ref, c.second_ref)]
    if not found:
        return []
    events = {e.id: e for e in await agenda.list_events(scope, lo, hi)}
    out: list[Candidate] = []
    for c in found:
        cand = conflict_candidate(event_id, c, events, timezone=timezone, labels=labels)
        if cand is not None:
            out.append(cand)
    return out
