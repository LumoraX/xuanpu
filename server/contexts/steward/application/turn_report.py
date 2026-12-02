"""一轮管家的收口补充：不认识的人、没法到外面查、头几天的一句认识、禀报（验收 8、11、13）。

在出处核对之后、交回回复之前按顺序做：

1. 领会里提到的人，记忆里（断言与实体）都没有 → 回复开头说「我还不了解某某」；
2. 要到外面查、本轮没搜成且搜索没接或用不了 → 回复带上 ``OUTSIDE_UNAVAILABLE``，把主人这句话记成
   ``pending`` 的断言（值是主人的原话，所以标主人；原话不是主人的就标外来），并出一条
   ``outside_unavailable`` 候选；没记下就在回复里照实加一句 ``OUTSIDE_NOT_NOTED``；
3. 禀报：本轮候选（撞车、到外面不可用）加上到点的跟进，交给注意力预算；推出来的每条一句接在回复
   后面（到外面不可用那条上一步已经说了，不重复），至多 ``max_surfaced`` 条；跟进类的登记提过了。
   推出来的候选摘要引了外来内容时，整条回复随之标那条的标签（下一轮不进规划）；
4. 头几天窗口内、回复本身没在问主人时，附一句还没问过的认识问题并登记，``asks_owner`` 置真。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.steward.application.external import external_label
from server.contexts.steward.domain.attention import Candidate
from server.contexts.steward.domain.labels import join_labels
from server.contexts.steward.domain.onboarding import QUESTIONS, in_window, next_question
from server.contexts.steward.domain.wording import (
    OUTSIDE_NOT_NOTED,
    OUTSIDE_UNAVAILABLE,
    concern_line,
    unknown_person,
)
from server.contexts.steward.proactive.rules import stable_id
from server.kernel.errors import PlatformError
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.memory.api import MemoryApi
    from server.contexts.steward.application.ports import AttentionBudget, FollowUpSource
    from server.contexts.steward.application.soul_service import SoulService
    from server.contexts.steward.application.turn_tools import TurnState
    from server.kernel.config_sections.steward import StewardSection
    from server.kernel.connectors.sources import WebSearch
    from server.kernel.scope import Label

_log = logging.getLogger(__name__)

FOLLOWUP_PREFIX = "fu-"
"""跟进文档 id 的前缀（``stable_id("fu-…", …)``）：推出来的候选以它开头的是跟进，要登记提过了。"""
_UNKNOWN_MARK = "还不了解"
_OUTSIDE_TAIL = "，先记成待核实，等能查了再告诉你。"


class TurnReporter:
    """收口时的补充：说实话、认识主人、按注意力预算禀报。"""

    def __init__(self, *, souls: SoulService, memory: Callable[[], MemoryApi],
                 web_search: Callable[[], WebSearch | None], attention: AttentionBudget,
                 followups: FollowUpSource, section: StewardSection,
                 clock: Callable[[], datetime]) -> None:
        """注入魂与档案、记忆、搜索（没接为 None）、注意力预算、跟进、配置段与时钟。"""
        self._souls = souls
        self._memory = memory
        self._web_search = web_search
        self._attention = attention
        self._followups = followups
        self._section = section
        self._clock = clock

    async def finish(self, state: TurnState, text: str, *, asks_owner: bool,
                     label: Label) -> tuple[str, bool, Label]:
        """按模块文档的顺序补全回复，交回（文字，是否在问主人，标签）。"""
        text = await self._unknown_people(state, text)
        text = await self._outside(state, text)
        text, label = await self._report(state, text, label)
        text, asks_owner = await self._onboarding(state, text, asks_owner)
        return text, asks_owner, label

    async def _unknown_people(self, state: TurnState, text: str) -> str:
        """领会里提到、记忆里没有的人：回复开头说「我还不了解某某」。"""
        if state.intent is None or _UNKNOWN_MARK in text:
            return text
        unknown: list[str] = []
        for name in dict.fromkeys(n.strip() for n in state.intent.people if n.strip()):
            memory = self._memory()
            if await memory.find(state.scope, subject=SubjectRef("person", name)):
                continue
            if await memory.entities(state.scope, q=name):
                continue
            unknown.append(name)
        if not unknown:
            return text
        return "".join(unknown_person(n) for n in unknown) + text

    def _outside_unavailable(self, state: TurnState) -> bool:
        """要到外面、本轮没搜成，且搜索没接或用不了。"""
        if state.intent is None or state.intent.needs_outside == "none" or state.searched:
            return False
        return state.outside_unavailable or self._web_search() is None

    async def _outside(self, state: TurnState, text: str) -> str:
        """没法到外面查：照实说、记成待核实、出一条候选。"""
        if not self._outside_unavailable(state):
            return text
        assert state.intent is not None  # _outside_unavailable 已判过
        if OUTSIDE_UNAVAILABLE not in text:
            text = f"{text}\n\n{OUTSIDE_UNAVAILABLE}{_OUTSIDE_TAIL}"
        message = state.message
        # 值是主人的原话：主人的话标主人；不是（不该发生）就如实标外来
        label = OWNER_LABEL if message.label.trust == "owner" else external_label(message.label)
        try:
            # 主语是主人自己（记忆的字符串主语只认实体 id）：「主人有一件待核实的事」，值是原话
            await self._memory().record(state.scope, AssertionDraft(
                subject="self", predicate="待核实", value=message.text,
                provenance="pending", source_kind="conversation", source_ref=message.id,
                label=label))
        except PlatformError as exc:
            _log.warning("没法到外面查的事没记进记忆（%s），消息 %s", exc.code, message.id)
            text = f"{text}{OUTSIDE_NOT_NOTED}"
        state.candidates.append(Candidate(
            stable_id("concern-outside", message.id), "outside_unavailable", ref=message.id,
            evidence_ref=None, summary=OUTSIDE_UNAVAILABLE, urgency=1.0, label=label))
        return text

    async def _report(self, state: TurnState, text: str, label: Label) -> tuple[str, Label]:
        """禀报：候选过注意力预算，推出来的接在回复后面，跟进类登记提过了。"""
        now = self._clock()
        candidates = [*state.candidates, *await self._followups.due_candidates(state.scope, now)]
        if not candidates:
            return text, label
        chosen = await self._attention.apply(state.scope, candidates, now=now)
        said = [c for c in chosen.surfaced if c.kind != "outside_unavailable"]
        said = said[:self._section.max_surfaced]
        if said:
            text = "\n\n".join([text, "\n".join(concern_line(c) for c in said)])
        label = join_labels([label, *(c.label for c in said)])
        nudged = [c.stable_id for c in chosen.surfaced if c.stable_id.startswith(FOLLOWUP_PREFIX)]
        if nudged:
            await self._followups.mark_nudged(state.scope, nudged, now)
        return text, label

    async def _onboarding(self, state: TurnState, text: str,
                          asks_owner: bool) -> tuple[str, bool]:
        """头几天：回复没在问主人时附一句认识问题；回复里已有一句就不再加。"""
        if asks_owner:
            return text, asks_owner
        profile = await self._souls.profile(state.scope)
        if not in_window(profile.onboarding_started_at, self._clock(),
                         days=self._section.onboarding_days):
            return text, asks_owner
        if any(question in text for _, question in QUESTIONS):
            return text, True
        picked = next_question(profile.onboarding_asked,
                               outward_asked=profile.outward_asked_at is not None)
        if picked is None:
            return text, asks_owner
        key, question = picked
        await self._souls.mark_asked(state.scope, key)
        return f"{text}\n\n{question}", True
