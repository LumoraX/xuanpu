"""给 ``judge_gap`` 备料（设计稿第 5.2 节输入）：本轮原话、领会的人名、染没染外来、搜索接没接，记忆里
出现在原话中的人与组织、这个对象有没有已证实的断言，近 14 天的日程有没有提到它。只读，不改任何东西。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from server.contexts.steward.domain.intent import said_in
from server.contexts.steward.inquiry.domain.gaps import GapFacts, GapVerdict, judge_gap

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.memory.api import Entity, MemoryApi
    from server.kernel.scope import Scope

ANCHOR_DAYS = 14
_LIMIT = 200


def _said(entity: Entity, text: str) -> bool:
    """实体的名字或别名出现在原话里。"""
    return any(said_in(n, text) for n in (entity.name, *entity.aliases) if n)


class GapJudge:
    """从记忆、日程与本轮取料，交给 ``judge_gap``。"""

    def __init__(self, *, memory: Callable[[], MemoryApi], agenda: Callable[[], AgendaApi],
                 clock: Callable[[], datetime]) -> None:
        """注入记忆、日程与时钟。"""
        self._memory = memory
        self._agenda = agenda
        self._clock = clock

    async def judge(self, scope: Scope, owner_text: str, *, people: Sequence[str],
                    tainted: bool, search_connected: bool) -> GapVerdict:
        """判这一句要不要到外面查。"""
        mem = self._memory()
        persons = [e for e in await mem.entities(scope, kind="person", limit=_LIMIT)
                   if _said(e, owner_text)]
        orgs = [e for e in await mem.entities(scope, kind="organization", limit=_LIMIT)
                if _said(e, owner_text)]
        names = tuple(dict.fromkeys([*people, *(e.name for e in persons)]))
        base = GapFacts(owner_text=owner_text, people=names,
                        organizations=tuple(e.name for e in orgs), tainted=tainted,
                        search_connected=search_connected)
        first = judge_gap(base)
        if first.kind == "none" or not first.subject:
            return first
        matched = [e for e in (*orgs, *persons) if first.subject in (e.name, *e.aliases)]
        verified = False
        if matched:
            found = await mem.find(scope, subject=matched[0].id, limit=_LIMIT)
            verified = any(a.provenance == "verified" for a in found)
        mentions = await self._mentioned(scope, first.subject)
        return judge_gap(GapFacts(owner_text=owner_text, people=names,
                                  organizations=base.organizations, tainted=tainted,
                                  search_connected=search_connected, verified_known=verified,
                                  agenda_mentions=mentions))

    async def _mentioned(self, scope: Scope, subject: str) -> bool:
        """近 14 天的日程标题里出现了这个对象。"""
        now = self._clock()
        events = await self._agenda().list_events(scope, now, now + timedelta(days=ANCHOR_DAYS))
        return any(subject in e.title for e in events)


__all__ = ["ANCHOR_DAYS", "GapJudge"]
