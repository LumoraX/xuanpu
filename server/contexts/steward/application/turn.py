"""一轮管家（上）：领会 → 归位 → 委托 → 办或派 → 回复（设计稿第 5 节「一轮管家」）。

顺序：

1. 头几天：开始计时；窗口内、上一条管家的话带着认识问题时用 ``ONBOARDING``，否则 ``OWNER_TASK``；
2. 第 0 轮只给 ``understand``；模型没给合格的领会就按字面处理并记 WARNING；
3. 领会之后由代码归位（事项、附件、事实、约定），不问主人怎么分类；
4. ``is_commission`` 为真时开一件委托（一句话只开一个），之后的模型调用都带这个 ``commission_id``；
5. 之后几轮给命令目录与规划工具（见 ``turn_tools.TurnTools.tools_for``）；
6. 收口：出处核对（已知断言 = 给规划看的可信记忆 ∪ 本轮新记的事实），解析器给主人的回答接在后面；
   再由 ``turn_report.TurnReporter`` 补上不认识的人、没法到外面查、禀报与头几天的一句认识。

撞车、搜索与先放放随动作做（``turn_checks.TurnChecks``）。「今天」按主人的时区算。

没配模型（任一轮 ``ModelNotConfigured``）：不再调模型，附件照样归位，回复 ``MODEL_NOT_CONFIGURED``。
``BudgetExceeded`` 按规定不会因 ``OWNER_TASK``/``ONBOARDING`` 发生；真发生了记 ERROR、照样归位、
用一句确定性的话收尾，不让这一轮炸掉。异常与日志里不放主人的话（对话服务会把异常写进日志）。

没有主人消息的一轮（``run_scheduled``，实现 ``ScheduledTurns``，契约稿第 6.1 节）：不伪造主人的话、
不领会、不归位；规划上下文开头一行「到点的事（source）：brief」；回复以管家消息写进对话，开头
「到点办的事：brief」；进度按 ``source`` 记，同一 ``source`` 办完再调是空操作。``ModelNotConfigured``、
``BudgetExceeded`` 照常往外抛（调用方决定怎么告诉主人）。
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.agenda_reading import AgendaReading
from server.contexts.steward.application.butler_messages import post_butler_message
from server.contexts.steward.application.external import (
    ExternalParser,
    external_label,
)
from server.contexts.steward.application.mail import MailReading
from server.contexts.steward.application.planner import (
    PlannerLoop,
    PlannerResult,
    build_messages,
    planner_system_prompt,
    planning_context,
)
from server.contexts.steward.application.ports import TurnOutcome
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.application.turn_checks import ScrubPolicies, TurnChecks
from server.contexts.steward.application.turn_report import TurnReporter
from server.contexts.steward.application.turn_tools import TurnState, TurnTools
from server.contexts.steward.domain.claims import ButlerReply, verify_claims
from server.contexts.steward.domain.labels import join_labels
from server.contexts.steward.domain.messages import Message
from server.contexts.steward.domain.onboarding import (
    ONBOARDING_MSG_PREFIX,
    QUESTIONS,
    in_window,
)
from server.contexts.steward.domain.wording import (
    FILING_FAILED,
    MODEL_NOT_CONFIGURED,
    MODEL_UNAVAILABLE,
    TURN_UNFINISHED,
)
from server.kernel.connectors.sources import Observation
from server.kernel.models.ports import BudgetExceeded, ModelNotConfigured, UsagePurpose
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.memory.api import Assertion, MemoryApi
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
    from server.contexts.steward.application.filing import Filing
    from server.contexts.steward.application.planner import PlanningContext
    from server.contexts.steward.application.ports import AttentionBudget, FollowUpSource
    from server.contexts.steward.application.reorganize import ReorganizeService
    from server.contexts.steward.application.soul_service import SoulService
    from server.contexts.steward.commission.api import CommissionApi
    from server.contexts.steward.domain.soul import ButlerProfile
    from server.contexts.steward.extensions import StewardExtensions
    from server.contexts.workshop.api import WorkshopApi
    from server.kernel.commands import CommandBus
    from server.kernel.config_sections.steward import StewardSection
    from server.kernel.connectors.sources import SourceDirectory, WebSearch
    from server.kernel.models.ports import ModelGateway
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)

_RECENT_LIMIT = 20
"""规划看最近几条对话（再按可信度过滤）。"""
_TRUSTED = frozenset({"owner", "verified"})
_MAX_BRIEF = 200
"""到点的事的交代至多几个字。"""
_SCHEDULED = "scheduled"
"""到点的一轮在进度里的种类：（scheduled, done）记办完。"""


def _check_scheduled(brief: str, labels: Sequence[Label]) -> None:
    """到点的事的入参规则：交代 1–200 字；标签非空且只许可信（owner、verified）。

    Raises:
        ValueError: 不合规则（调用方写错了）。
    """
    if not 1 <= len(brief) <= _MAX_BRIEF:
        raise ValueError(f"到点的事的交代须为 1–{_MAX_BRIEF} 字")
    if not labels or any(label.trust not in _TRUSTED for label in labels):
        raise ValueError("到点的事的标签必须给出，且只许 owner、verified")


def scheduled_message_id(source: str) -> str:
    """到点的一轮写进对话的管家消息 id：按 ``source`` 确定（重跑时认得出已经写过）。"""
    return "msg_sched_" + hashlib.sha256(source.encode("utf-8")).hexdigest()[:20]


def asked_onboarding(prior: Sequence[Message]) -> bool:
    """上一条管家的话是不是头几天的基础问询（按消息 id 前缀或文案识别）。"""
    for m in reversed(prior):
        if m.role == "butler":
            return m.id.startswith(ONBOARDING_MSG_PREFIX) or any(
                question in m.text for _, question in QUESTIONS
            )
    return False


def _memory_observation(a: Assertion) -> Observation:
    """外来的记忆换成账本里的一样外来东西（规划只见句柄）。"""
    subject = a.subject if isinstance(a.subject, str) else a.subject.name
    return Observation(source="memory", external_id=a.id, kind="assertion",
                       summary=f"{subject}，{a.predicate}：{a.value}", ref=f"memory://{a.id}",
                       fetched_at=a.recorded_at, label=a.label)


class TurnRunner:
    """一轮管家（实现 ``ButlerTurnRunner``）。"""

    def __init__(self, *, docs: StewardDocuments, souls: SoulService, filing: Filing,
                 actions: ButlerActions, catalog: ToolCatalog,
                 model: Callable[[], ModelGateway], commission: Callable[[], CommissionApi],
                 workshop: Callable[[], WorkshopApi], agenda: Callable[[], AgendaApi],
                 memory: Callable[[], MemoryApi], web_search: Callable[[], WebSearch | None],
                 policies: ScrubPolicies, attention: AttentionBudget, followups: FollowUpSource,
                 profiles: Callable[[], OwnerProfiles],
                 section: StewardSection, clock: Callable[[], datetime],
                 sources: Callable[[], SourceDirectory | None] | None = None,
                 bus: Callable[[], CommandBus] | None = None,
                 reorganize: ReorganizeService | None = None,
                 extensions: Callable[[], StewardExtensions] | None = None,
                 research: bool = False, planner_rules: str = "") -> None:
        """注入各端口（延迟取的用函数）与配置段；``agenda``、``web_search``、``profiles`` 给撞车、
        搜索与「今天」用，``policies`` 是搜索词的清洗依据（与 N4 同一来源），``attention``、
        ``followups`` 给禀报与先放放用；``sources`` 给读主人
        邮箱的 ``read_mail``（不给就没有这个工具）；``bus`` 给事务只读快照与 ``read_agenda``
        （不给就没有这个工具）。

        第二版的三样（缺省时与第一版逐字相同）：``extensions`` 是登记好的管家扩展；
        ``planner_rules`` 是组合模块按开着的段拼好的、接在规划规则后面的几行；``research`` 是
        ``research`` 段是否生效。
        """
        self._docs = docs
        self._extensions = extensions
        self._planner_rules = planner_rules
        self._souls = souls
        self._memory = memory
        self._section = section
        self._clock = clock
        self._agenda_reading = None if bus is None else AgendaReading(
            bus=bus, docs=docs, clock=clock)
        self._loop = PlannerLoop(model, tier=section.model_tier, max_rounds=section.max_rounds)
        self._checks = TurnChecks(agenda=agenda, web_search=web_search, policies=policies,
                                  profiles=profiles, followups=followups)
        self._reporter = TurnReporter(souls=souls, memory=memory, web_search=web_search,
                                      attention=attention, followups=followups,
                                      section=section, clock=clock)
        self._tools = TurnTools(
            docs=docs, filing=filing, actions=actions, catalog=catalog,
            parser=ExternalParser(model, tier=section.model_tier), commission=commission,
            workshop=workshop, checks=self._checks,
            mail=None if sources is None else MailReading(sources),
            agenda_reading=self._agenda_reading, reorganize=reorganize,
            extensions=extensions, research=research)

    async def run(self, scope: Scope, message: Message) -> TurnOutcome:
        """办这一轮。"""
        state = TurnState(scope, message, await TurnProgress.load(self._docs, scope, message.id))
        recent = await self._docs.recent(scope, limit=_RECENT_LIMIT)
        prior = [m for m in recent if m.id != message.id]
        profile = await self._souls.ensure_onboarding_started(scope)
        purpose = self._purpose(profile, prior)
        ctx = await self._context(state, prior)
        # 开轮时进账本的只是可信上下文旁的句柄；此后再进账本的外来东西都算本轮碰过外来内容
        state.ledger_baseline = state.ledger.count()
        soul = await self._souls.soul(scope)
        messages = build_messages(ctx, system_prompt=planner_system_prompt(
            soul.text, profile.name, extra_rules=self._planner_rules))
        try:
            result = await self._loop.run(
                scope, messages=messages, tools_for=partial(self._tools.tools_for, state),
                execute=partial(self._tools.execute, state), purpose=purpose,
                commission_id=lambda: state.commission_id, input_labels=ctx.labels,
                on_intent=partial(self._tools.on_intent, state))
        except ModelNotConfigured:
            _log.info("没配模型，消息 %s 只归位不办", message.id)
            return await self._fallback(state, MODEL_NOT_CONFIGURED)
        except BudgetExceeded:
            _log.error("一轮管家（%s）被用量上限拦下，按规定不该发生；消息 %s", purpose, message.id)
            return await self._fallback(state, MODEL_UNAVAILABLE)
        return await self._finish(state, result, known={aid for aid, _ in ctx.trusted_memory})

    async def run_scheduled(self, scope: Scope, *, commission_id: str, brief: str, source: str,
                            labels: Sequence[Label]) -> None:
        """办一件到点的事（实现 ``ScheduledTurns.run``）；同一 ``source`` 办完再调是空操作。

        Raises:
            ValueError: 交代或标签不合规则。
            ModelNotConfigured, BudgetExceeded: 照常往外抛，不记办完。
        """
        _check_scheduled(brief, labels)
        butler = scope.as_actor(BUTLER)
        progress = await TurnProgress.load(self._docs, butler, source)
        if progress.get(_SCHEDULED, "done") is not None:
            return
        # 只在内存里的「这一轮的消息」：不是主人的话、不写库；id 是来源，进度与幂等键都按它
        message = Message(id=source, role="butler", text="", at=self._clock(), attachments=(),
                          commission_ids=(commission_id,), cards=(),
                          label=join_labels(labels), n=0)
        state = TurnState(butler, message, progress, commission_id=commission_id, filed=True,
                          scheduled=True)
        prior = await self._docs.recent(butler, limit=_RECENT_LIMIT)
        ctx = await self._context(state, prior, query=brief, owner_text="")
        ctx = replace(ctx, lead=f"到点的事（{source}）：{brief}",
                      labels=tuple(dict.fromkeys([*labels, *ctx.labels])))
        state.ledger_baseline = state.ledger.count()
        soul = await self._souls.soul(butler)
        profile = await self._souls.profile(butler)
        result = await self._loop.run(
            butler, messages=build_messages(ctx, system_prompt=planner_system_prompt(
                soul.text, profile.name, extra_rules=self._planner_rules)),
            tools_for=partial(self._tools.tools_for, state),
            execute=partial(self._tools.execute, state), purpose=UsagePurpose.OWNER_TASK,
            commission_id=lambda: commission_id, input_labels=ctx.labels)
        outcome = await self._finish(state, result, known={aid for aid, _ in ctx.trusted_memory})
        await self._post_scheduled(butler, outcome, brief=brief, source=source,
                                   commission_id=commission_id, labels=labels)
        await progress.put(_SCHEDULED, "1", "done")

    async def _post_scheduled(self, scope: Scope, outcome: TurnOutcome, *, brief: str,
                              source: str, commission_id: str, labels: Sequence[Label]) -> None:
        """到点的一轮的回复以管家消息写进主对话；上次已写过（写完、记办完之前退出）就不再写。"""
        message_id = scheduled_message_id(source)
        if await self._docs.get_message(scope, message_id) is not None:
            return
        await post_butler_message(
            self._docs, scope, text=f"到点办的事：{brief}\n\n{outcome.reply.text}",
            clock=self._clock, proactive=False, cards=outcome.cards,
            commission_ids=(commission_id,), label=join_labels([outcome.label, *labels]),
            message_id=message_id)

    def _purpose(self, profile: ButlerProfile, prior: Sequence[Message]) -> UsagePurpose:
        """头几天窗口内、上一条管家的话在认识主人时用 ``ONBOARDING``，否则 ``OWNER_TASK``。"""
        if in_window(profile.onboarding_started_at, self._clock(),
                     days=self._section.onboarding_days) and asked_onboarding(prior):
            return UsagePurpose.ONBOARDING
        return UsagePurpose.OWNER_TASK

    async def _context(self, state: TurnState, prior: Sequence[Message], *,
                       query: str | None = None, owner_text: str | None = None
                       ) -> PlanningContext:
        """规划上下文：可信的对话与记忆进上下文；外来的记忆进账本，只给句柄；secret 都不进。

        ``query`` 是找记忆用的文字，``owner_text`` 是主人这句话（到点的一轮为 ``""``）；不给时
        两者都是本轮那条主人消息的原话（普通一轮）。
        各扩展的块接在可信记忆之后，块里说到的断言记进 ``state.extension_known``。
        """
        scope = state.scope
        query = state.message.text if query is None else query
        owner_text = state.message.text if owner_text is None else owner_text
        found = await self._memory().find(scope, text=query)
        found += await self._memory().preferences(scope)
        assertions = list({a.id: a for a in found}.values())
        handles: list[dict[str, str]] = []
        for a in assertions:
            if a.state == "active" and a.label.trust == "external" \
                    and a.label.sensitivity != "secret":
                handles.append(state.ledger.descriptor(state.ledger.add(_memory_observation(a))))
        tz_name = await self._checks.timezone(scope)
        extra = [] if self._agenda_reading is None \
            else await self._agenda_reading.snapshot(scope, tz_name)
        if self._extensions is not None:
            extra.extend(await self._extensions().context(scope, owner_text))
        for block in extra:
            state.extension_known.update(block.assertion_ids)
        zone = ZoneInfo(tz_name)
        return planning_context(owner_text, messages=prior, assertions=assertions,
                                handles=handles,
                                today=self._clock().astimezone(zone).date().isoformat(),
                                extra=extra)

    async def _ensure_filed(self, state: TurnState) -> None:
        """模型没走到归位（没领会、没配模型）时，代码照样把附件归位（事项不靠提示）。"""
        if not state.filed:
            await self._tools.file(state, state.intent)

    async def _fallback(self, state: TurnState, text: str) -> TurnOutcome:
        """不再调模型：照样归位，用确定性的话回复。"""
        await self._ensure_filed(state)
        if state.filing_failed:
            text = f"{text}{FILING_FAILED}"
        return self._outcome(state, ButlerReply(text), asks_owner=False, label=OWNER_LABEL)

    async def _finish(self, state: TurnState, result: PlannerResult, *,
                      known: set[str]) -> TurnOutcome:
        """收口：补归位、出处核对、接上解析器给主人的回答。"""
        await self._ensure_filed(state)
        reply = result.reply
        if reply is None:
            _log.warning("规划没给回复（轮次用完：%s），消息 %s", result.exhausted,
                         state.message.id)
            reply = ButlerReply(TURN_UNFINISHED)
        reply = verify_claims(reply, known | set(state.fact_ids) | state.extension_known)
        text, label = reply.text, OWNER_LABEL
        if state.filing_failed:
            text = f"{text}{FILING_FAILED}"
        answers = state.ledger.answers()
        if answers:
            # 解析器的回答出自外来内容：接在回复后面给主人看，整条回复标 external，下一轮不进规划
            text = "\n\n".join([text, *(answer for _, answer in answers)])
            label = self._answers_label(state, [handle for handle, _ in answers])
        text, asks_owner, label = await self._reporter.finish(
            state, text, asks_owner=result.asks_owner, label=label)
        return self._outcome(state, ButlerReply(text, reply.claims),
                             asks_owner=asks_owner, label=label)

    @staticmethod
    def _answers_label(state: TurnState, handles: Sequence[str]) -> Label:
        """带解析器回答的回复的标签：各样外来东西的标签（可信度强制 external）合并取最严。"""
        return join_labels(external_label(state.ledger.observation(h).label) for h in handles)

    @staticmethod
    def _outcome(state: TurnState, reply: ButlerReply, *, asks_owner: bool,
                 label: Label) -> TurnOutcome:
        """交回这一轮的结果。"""
        commission_ids = () if state.commission_id is None else (state.commission_id,)
        return TurnOutcome(reply=reply, cards=tuple(state.cards), commission_ids=commission_ids,
                           asks_owner=asks_owner, label=label)
