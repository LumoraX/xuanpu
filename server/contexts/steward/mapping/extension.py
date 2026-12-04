"""管家扩展 ``relation_map``：每一轮「对照版图」（N5 设计稿 5.9）。

- ``context``：和主人这句话有关的关联（至多 6 行）、语义命中（至多 4 行）、认出的人身上说法对不上的地方
  （至多 2 行），共 ≤ 12 行；只放可信（主人说的、已证实）的数据，推演的行尾写「推演」；2.5 秒硬超时。
- ``on_intent``：① 本轮提到的人里两两在版图上相遇、路上有对立关系或利害词 → ``interest`` 候选；② 领会出的
  单值事实与记忆对不上 → 交一行口径提醒；③ 本轮认出的人有在开的矛盾、且至少一边是主人说的或已证实 →
  ``contradiction`` 候选。候选经 L8 的注意力预算；外来的候选标签如实是外部，文字只给可信的。
- 规划工具 ``relation_map_explore``：可信的关联交回文字，外来的进外来账本、只给句柄。
- 不调通知、不进晨报；没人提起的矛盾只在「更多」与舞台上看得到。
"""

from __future__ import annotations

from datetime import UTC, datetime
from itertools import combinations
from typing import TYPE_CHECKING

import anyio
from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.domain.attention import Candidate
from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.contexts.steward.mapping.interest import interest_evidence
from server.contexts.steward.mapping.wording import (
    EXTERNAL_MAX,
    SINGLE_VALUED_WORDS,
    assertion_line,
    clip,
    month,
    predicate_name,
    provenance_text,
    relation_line,
    trusted,
)
from server.contexts.steward.proactive.rules import stable_id
from server.kernel.connectors.sources import Observation

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.memory.api import Assertion, Contradiction, MemoryApi, Relation
    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.scope import Label, Scope

__all__ = ["NAME", "RULES", "TOOL", "ExploreArgs", "RelationMapExtension"]

NAME = "relation_map"
TOOL = "relation_map_explore"
RULES = "\n".join((
    "- 标「推演」的关联只能说成可能，不说成事实。",
    "- 说法对不上的，只在和眼前这件事有关时提一句，说清哪条是谁、何时说的，问主人信哪条。",
    "- 看到两人之间有利害，约之前先提，不替主人决定。",
))
OWNER_STATED = ("owner_said", "verified")
_RELATIONS, _SEMANTIC, _CONFLICTS, _SUBJECTS = 6, 4, 2, 3


class ExploreArgs(BaseModel):
    """``relation_map_explore`` 的入参。"""

    model_config = ConfigDict(extra="forbid")
    target: str = Field(min_length=1, max_length=100, description="人、公司或事的名字")
    hops: int = Field(default=2, ge=1, le=3, description="走几层关系")


def _value(a: Assertion) -> str:
    """摘要里的值：外面来的至多 60 字并注「外面来的，待核实」。"""
    if a.label.trust == "external":
        return f"{clip(a.value, EXTERNAL_MAX)}（外面来的，待核实）"
    return a.value


class RelationMapExtension:
    """管家扩展 ``relation_map``。"""

    name = NAME

    def __init__(self, *, memory: Callable[[], MemoryApi],
                 clock: Callable[[], datetime] = lambda: datetime.now(UTC),
                 context_timeout_seconds: float = 2.5) -> None:
        """注入记忆（延迟取）、时钟与上下文的硬超时。"""
        self._memory = memory
        self._clock = clock
        self._timeout = context_timeout_seconds

    def rules(self) -> str:
        """接在规划规则后面的三行。"""
        return RULES

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """一个工具：顺着关系版图查一个名字。"""
        return [PlannerTool(TOOL, "顺着记忆里的关系版图查一个人、公司或事：和谁相连、经几层；"
                            "标「推演」的只是可能", ExploreArgs)]

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """可信的关联交回文字；外来的进外来账本、只给句柄。"""
        if tool != TOOL or not isinstance(arguments, ExploreArgs):
            return f"没有工具 {tool}。"
        rels = await self._memory().related(turn.scope, text=arguments.target,
                                            hops=arguments.hops, limit=20)
        lines, handles = [], []
        for r in rels:
            line = relation_line(r)
            if trusted(r.label.trust, r.label.sensitivity):
                lines.append(line)
            elif r.label.sensitivity != "secret":
                handles.append(turn.add_external(Observation(
                    source="memory", external_id=r.relation_id or ",".join(r.assertion_ids),
                    kind="relation", summary=line, ref=f"memory:{r.object_id}",
                    fetched_at=self._clock(), label=r.label)))
        if not lines and not handles:
            return "记忆里没有和这个名字相连的。"
        if handles:
            lines.append(f"另有外来的关联（待核实，只给句柄）：{'、'.join(handles)}")
        return "\n".join(lines)

    # ---- 上下文 ----

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """「关系版图」一块；超过时限抛 ``TimeoutError``（这一轮照常、这块不进）。"""
        if not owner_text.strip():
            return None
        with anyio.fail_after(self._timeout):
            return await self._context(scope, owner_text)

    async def _context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """关联、语义命中、矛盾三段。"""
        mem = self._memory()
        lines: list[str] = []
        labels: list[Label] = []
        ids: list[str] = []
        rels = await mem.related(scope, text=owner_text, hops=2, limit=20)
        good = [r for r in rels if trusted(r.label.trust, r.label.sensitivity)][:_RELATIONS]
        for r in good:
            lines.append(relation_line(r))
            labels.append(r.label)
            ids.extend(r.assertion_ids)
        seen = {i for r in rels for i in r.assertion_ids}
        hits = [a for a in await mem.semantic(scope, owner_text, limit=8)
                if trusted(a.label.trust, a.label.sensitivity) and a.id not in seen][:_SEMANTIC]
        for a in hits:
            lines.append(assertion_line(a, await self._name(scope, a.subject)))
            labels.append(a.label)
            ids.append(a.id)
        subjects = list(dict.fromkeys(r.subject_id for r in rels))[:_SUBJECTS]
        for c in (await self._conflicts(scope, subjects))[:_CONFLICTS]:
            if trusted(c.label.trust, c.label.sensitivity):
                lines.append(await self._conflict_line(scope, c))
                labels.append(c.label)
                ids.extend(c.assertion_ids)
        if not lines:
            return None
        return ContextLines("关系版图", tuple(lines), tuple(dict.fromkeys(labels)),
                            tuple(dict.fromkeys(ids)))

    async def _name(self, scope: Scope, subject: object) -> str:
        """断言主语的名字。"""
        if isinstance(subject, str):
            found = await self._memory().entity(scope, subject)
            return subject if found is None else found.name
        return str(getattr(subject, "name", subject))

    async def _conflicts(self, scope: Scope, subjects: Sequence[str]) -> list[Contradiction]:
        """这些人身上在开的矛盾。"""
        out: list[Contradiction] = []
        for s in subjects:
            out.extend(await self._memory().contradictions(scope, subject=s, state="open"))
        return out

    async def _members(self, scope: Scope, c: Contradiction) -> list[Assertion]:
        """矛盾里的各条断言（现取）。"""
        rows = await self._memory().find(scope, subject=c.subject_id, limit=200)
        return [a for a in rows if a.id in c.assertion_ids]

    async def _conflict_line(self, scope: Scope, c: Contradiction) -> str:
        """一行矛盾：各种说法、谁说的、何时记的。"""
        said = "／".join(f"{_value(a)}（{provenance_text(a.provenance)}，{month(a.recorded_at)}记）"
                        for a in await self._members(scope, c))
        return clip(f"{c.subject_name}的{predicate_name(c.predicate)}有几种说法：{said}")

    # ---- 领会之后 ----

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """利害、口径、矛盾（见模块说明）；交回只含可信内容的文字。"""
        people = await self._people(turn.scope, intent.people, turn.owner_text)
        parts = await self._interests(turn, people)
        parts.extend(await self._wording(turn.scope, intent))
        parts.extend(await self._contradictions(turn, people))
        return "\n".join(parts) or None

    async def _people(self, scope: Scope, names: Sequence[str], text: str) -> list[str]:
        """本轮提到的人：领会出的名字恰好认出一位的，加原话里认出的（至多 4 位）。"""
        mem = self._memory()
        out: list[str] = []
        for name in names:
            found = [e.id for e in await mem.entities(scope, q=name, limit=5)
                     if e.name == name or name in e.aliases]
            if len(found) == 1:
                out.append(found[0])
        if text.strip():
            out.extend(r.subject_id for r in await mem.related(scope, text=text, hops=1,
                                                               limit=20))
        return [p for p in dict.fromkeys(out) if p.startswith("ent_")][:4]

    async def _interests(self, turn: TurnHandle, people: Sequence[str]) -> list[str]:
        """两两找相遇的地方与利害。"""
        parts: list[str] = []
        for a, b in combinations(sorted(people), 2):
            found = await self._interest(turn.scope, a, b)
            if found is None:
                continue
            evidence, names, label = found
            summary = clip(f"{names[0]}和{names[1]}之间可能有利害：{_value(evidence)}"
                           f"（{provenance_text(evidence.provenance)}）")
            turn.add_candidate(Candidate(
                stable_id("concern-interest", a, b, evidence.id), "interest", evidence.id,
                evidence.id, summary, urgency=0.8, label=label))
            if trusted(label.trust, label.sensitivity):
                parts.append(f"隐性利害：{summary}")
        return parts

    async def _interest(self, scope: Scope, a: str,
                        b: str) -> tuple[Assertion, tuple[str, str], Label] | None:
        """两人在版图上相遇（路长 ≤ 4）且路上有利害：交回证据、两人的名字与这条路最严的标签。"""
        mem = self._memory()
        ra = {r.object_id: r for r in await mem.related(scope, entity_id=a, hops=2, limit=100)}
        rb = {r.object_id: r for r in await mem.related(scope, entity_id=b, hops=2, limit=100)}
        meets: list[tuple[set[str], list[Relation]]] = []
        if b in ra:
            meets.append(({a, b}, [ra[b]]))
        meets.extend(({a, b, m}, [ra[m], rb[m]]) for m in sorted(set(ra) & set(rb)))
        for nodes, path in meets:
            ids = {i for r in path for i in r.assertion_ids}
            rows: list[Assertion] = []
            for node in sorted(n for n in nodes if n.startswith("ent_")):
                rows.extend(x for x in await mem.find(scope, subject=node, limit=200)
                            if x.id in ids)
            evidence = interest_evidence(rows)
            if evidence is not None:
                labels = [*(r.label for r in path), evidence.label]
                label = next((lb for lb in labels if lb.trust == "external"), evidence.label)
                return evidence, (await self._name(scope, a), await self._name(scope, b)), label
        return None

    async def _wording(self, scope: Scope, intent: Intent) -> list[str]:
        """领会出的单值事实与记忆里可信的旧值对不上：交一行口径提醒。"""
        mem = self._memory()
        out: list[str] = []
        for fact in intent.facts:
            predicate = SINGLE_VALUED_WORDS.get(fact.predicate.strip().lower())
            if predicate is None:
                continue
            for e in await mem.entities(scope, q=fact.subject, limit=5):
                if e.name != fact.subject and fact.subject not in e.aliases:
                    continue
                for old in await mem.find(scope, subject=e.id, limit=200):
                    if old.predicate != predicate or not trusted(old.label.trust) \
                            or old.value in fact.value or fact.value in old.value:
                        continue
                    out.append(clip(
                        f"口径：主人这次说{fact.subject}{predicate_name(predicate)}是{fact.value}，"
                        f"记忆里是{old.value}（{provenance_text(old.provenance)}，"
                        f"{month(old.recorded_at)}记）；记之前按主人的意思用 memory.correct "
                        "改旧的或两条都留，拿不准顺口问一句。", 200))
        return out[:2]

    async def _contradictions(self, turn: TurnHandle, people: Sequence[str]) -> list[str]:
        """本轮认出的人身上在开的矛盾：至少一边是主人说的或已证实才成候选。"""
        parts: list[str] = []
        for c in (await self._conflicts(turn.scope, people[:_SUBJECTS]))[:_CONFLICTS]:
            members = await self._members(turn.scope, c)
            if not any(a.provenance in OWNER_STATED for a in members):
                continue
            line = await self._conflict_line(turn.scope, c)
            turn.add_candidate(Candidate(stable_id("concern-ctr", c.id), "contradiction", c.id,
                                         members[0].id, line, urgency=0.6, label=c.label))
            if trusted(c.label.trust, c.label.sensitivity):
                parts.append(f"说法对不上：{line}")
        return parts
