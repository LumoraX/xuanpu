"""给 ``judge_gap`` 备料（设计稿第 5.2 节输入）：本轮原话、领会的人名与组织名、染没染外来、
搜索接没接，记忆里出现在原话中的人与组织、对象有没有已证实或基础档案断言，近 14 天的日程
有没有提到它。只读，不改任何东西。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from server.contexts.steward.domain.intent import said_in
from server.contexts.steward.inquiry.adapters import documents as store
from server.contexts.steward.inquiry.domain.gaps import (
    GapFacts,
    GapVerdict,
    ProfileGap,
    clean_org_candidates,
    has_public_person_context,
    judge_gap,
    signals,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.memory.api import Entity, MemoryApi
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

ANCHOR_DAYS = 14
_LIMIT = 200
_ENTITY_LOOKUP = 20
_MAX_PROFILE_GAPS = 2
_STRUCTURAL_PREDICATES = frozenset({"相关项目", "note.相关项目"})


def _said(entity: Entity, text: str) -> bool:
    """实体的名字或别名出现在原话里。"""
    return any(said_in(n, text) for n in (entity.name, *entity.aliases) if n)


def _match_entity(entities: Sequence[Entity], name: str) -> Entity | None:
    """按精确名字或别名找实体。"""
    for ent in entities:
        if ent.name == name or name in ent.aliases:
            return ent
    return None


class GapJudge:
    """从记忆、日程与本轮取料，交给 ``judge_gap``。"""

    def __init__(self, *, memory: Callable[[], MemoryApi], agenda: Callable[[], AgendaApi],
                 clock: Callable[[], datetime],
                 storage: Callable[[], Storage] | None = None) -> None:
        """注入记忆、日程、时钟与可选存储（用于对已查证对象去重）。"""
        self._memory = memory
        self._agenda = agenda
        self._clock = clock
        self._storage = storage

    async def judge(self, scope: Scope, owner_text: str, *, people: Sequence[str],
                    organizations: Sequence[str] = (), tainted: bool,
                    search_connected: bool) -> GapVerdict:
        """判这一句要不要到外面查（含管家自主识别空档案实体缺口）。"""
        mem = self._memory()
        persons = [e for e in await mem.entities(scope, kind="person", limit=_LIMIT)
                   if _said(e, owner_text)]
        orgs = [e for e in await mem.entities(scope, kind="organization", limit=_LIMIT)
                if _said(e, owner_text)]
        names = tuple(dict.fromkeys([*people, *(e.name for e in persons)]))
        said_orgs = [o.strip() for o in organizations if o.strip() and said_in(o.strip(), owner_text)]
        org_tuple = tuple(dict.fromkeys([*said_orgs, *(e.name for e in orgs)]))
        base = GapFacts(owner_text=owner_text, people=names, organizations=org_tuple,
                        tainted=tainted, search_connected=search_connected)
        first = judge_gap(base)
        if first.kind == "none" and first.rule == 2 and not tainted:
            gaps = await self._profile_gaps(
                scope, owner_text, base, people=names, organizations=org_tuple,
                memory_orgs=orgs, memory_persons=persons)
            return judge_gap(replace(base, profile_gaps=tuple(gaps))) if gaps else first
        if first.kind == "none" or not first.subject:
            return first
        matched = [e for e in (*orgs, *persons) if first.subject in (e.name, *e.aliases)]
        verified = False
        if matched:
            found = await mem.find(scope, subject=matched[0].id, limit=_LIMIT)
            verified = any(a.provenance == "verified" for a in found)
        mentions = await self._mentioned(scope, first.subject)
        return judge_gap(GapFacts(owner_text=owner_text, people=names,
                                  organizations=org_tuple, tainted=tainted,
                                  search_connected=search_connected, verified_known=verified,
                                  agenda_mentions=mentions))

    async def _profile_gaps(
        self,
        scope: Scope,
        owner_text: str,
        base: GapFacts,
        *,
        people: tuple[str, ...],
        organizations: tuple[str, ...],
        memory_orgs: Sequence[Entity],
        memory_persons: Sequence[Entity],
    ) -> list[ProfileGap]:
        """检查本句提到的组织与带公开职业语境的人物：记忆尚无基础档案且未查过的，列为补全缺口。"""
        if signals(base).private:
            return []
        inquired = await self._inquired_subjects(scope)
        gaps: list[ProfileGap] = []
        org_candidates = clean_org_candidates(owner_text, organizations, private=False)
        for org_name in org_candidates:
            if org_name in inquired or not said_in(org_name, owner_text):
                continue
            if await self._entity_has_profile(scope, "organization", org_name, memory_orgs):
                continue
            gaps.append(ProfileGap(subject=org_name[:40], kind="organization"))
            if len(gaps) >= _MAX_PROFILE_GAPS:
                return gaps
        if has_public_person_context(owner_text, organizations=org_candidates):
            context_org = org_candidates[0][:40] if org_candidates else ""
            for person_name in people:
                cleaned = person_name.strip()
                if len(cleaned) < 2 or cleaned in inquired or not said_in(cleaned, owner_text):
                    continue
                if await self._entity_has_profile(scope, "person", cleaned, memory_persons):
                    continue
                gaps.append(ProfileGap(subject=cleaned[:40], kind="person", context=context_org))
                if len(gaps) >= _MAX_PROFILE_GAPS:
                    break
        return gaps

    async def _entity_has_profile(
        self,
        scope: Scope,
        kind: Literal["organization", "person"],
        name: str,
        cached: Sequence[Entity],
    ) -> bool:
        """实体在记忆里是否已有实质性的背景/档案断言（排除纯项目归属与关系边）。"""
        ent = _match_entity(cached, name)
        mem = self._memory()
        if ent is None:
            found = await mem.entities(scope, kind=kind, q=name, limit=_ENTITY_LOOKUP)
            ent = _match_entity(found, name)
        if ent is None:
            return False
        assertions = await mem.find(scope, subject=ent.id, limit=_LIMIT)
        return any(
            a.state == "active"
            and not a.predicate.startswith("rel.")
            and a.predicate not in _STRUCTURAL_PREDICATES
            for a in assertions
        )

    async def _inquired_subjects(self, scope: Scope) -> set[str]:
        """已经在查、查完或明确无外网搁下的对象，避免每轮重复发起。"""
        if self._storage is None:
            return set()
        prior = await store.query(self._storage().documents, scope)
        return {
            i.subject for i in prior
            if i.subject and (i.state in ("open", "running", "resolved")
                              or i.shelved_reason == "no_outside")
        }

    async def _mentioned(self, scope: Scope, subject: str) -> bool:
        """近 14 天的日程标题里出现了这个对象。"""
        now = self._clock()
        events = await self._agenda().list_events(scope, now, now + timedelta(days=ANCHOR_DAYS))
        return any(subject in e.title for e in events)


__all__ = ["ANCHOR_DAYS", "GapJudge"]
