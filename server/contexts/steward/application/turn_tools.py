"""一轮管家的工具：每轮给哪些、领会之后怎么归位与开委托、每个工具怎么执行。

``TurnState`` 是一轮里攒下的东西（外来账本、领会、事项、委托、卡片……），只活在一轮里。

给规划看的工具结果只说办没办成、对象的 id 与闸门的理由，**不回显命令交回的数据，也不回显处理函数
的出错原话**（里面可能有外来内容写成的标题等）；入参不合模式时只说哪个字段错在哪。外来正文一律进
账本，规划只拿句柄（CaMeL，设计稿第 5 节）。

本轮读过外来内容、或有外来的东西进了账本（搜索结果、含外来内容的旧对话）之后，``TurnState.tainted``
为真：之后派的命令、先放放、搜索、派工一律带外部标签（来源因此是 ``external_derived``；派工的标签放在
``JobSpec.labels``，工坊据此给成果取最严的），不出改魂与改名字的提议卡（合并评审 M1、I5）。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, ValidationError

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.external import ExternalLedger
from server.contexts.steward.application.filing import MatterUnavailable
from server.contexts.steward.application.planner import (
    CONSULT_ARTISANS,
    DISPATCH_ARTISAN,
    FOLLOW_UP_LATER,
    PROPOSE_PROFILE,
    PROPOSE_SOUL,
    READ_AGENDA,
    READ_EXTERNAL,
    READ_MAIL,
    REORGANIZE_MEMORY,
    REPLY,
    SEARCH_CONVERSATION,
    UNDERSTAND,
    WEB_SEARCH,
    ConsultArtisansArgs,
    DispatchArtisanArgs,
    ProposeProfileArgs,
    ProposeSoulArgs,
    ReadExternalArgs,
    ReorganizeMemoryArgs,
    SearchConversationArgs,
    tool_spec,
)
from server.contexts.steward.application.progress import FILING_DONE
from server.contexts.steward.commission.api import CommissionStep
from server.contexts.steward.domain.intent import Intent
from server.contexts.steward.domain.messages import (
    ConsultCard,
    ProfileProposalCard,
    SoulProposalCard,
)
from server.contexts.steward.extensions import TurnHandle
from server.contexts.workshop.api import ConsultSpec, JobSpec
from server.kernel.connectors.sources import Observation
from server.kernel.errors import PlatformError
from server.kernel.models.ports import BudgetExceeded, ModelNotConfigured
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
    from server.contexts.steward.application.agenda_reading import AgendaReading
    from server.contexts.steward.application.external import ExternalParser
    from server.contexts.steward.application.filing import Filing
    from server.contexts.steward.application.mail import MailReading
    from server.contexts.steward.application.planner import ToolCall
    from server.contexts.steward.application.progress import TurnProgress
    from server.contexts.steward.application.reorganize import ReorganizeService
    from server.contexts.steward.application.turn_checks import TurnChecks
    from server.contexts.steward.commission.api import CommissionApi
    from server.contexts.steward.domain.attention import Candidate
    from server.contexts.steward.domain.messages import Card, Message
    from server.contexts.steward.extensions import (
        PlannerTool,
        StewardExtension,
        StewardExtensions,
    )
    from server.contexts.workshop.api import WebTool, WorkshopApi
    from server.kernel.commands import CommandResult
    from server.kernel.scope import Scope, Trust

_log = logging.getLogger(__name__)

_A = TypeVar("_A", bound=BaseModel)
_TRUSTED = frozenset({"owner", "verified"})
_EXT_HANDLE = re.compile(r"\$ext|\bext:\d")
"""外来值的句柄或引用；出现在给匠人的交代里，交代就带外部标签。"""
_SEARCH_LIMIT = 10
"""``search_conversation`` 一次最多交回几条。"""


@dataclass
class TurnState:
    """一轮管家里攒下的东西。"""

    scope: Scope
    message: Message
    progress: TurnProgress
    """这条话那一轮已办成的副作用（重跑时据此不重复动手）。"""
    ledger: ExternalLedger = field(default_factory=ExternalLedger)
    intent: Intent | None = None
    filed: bool = False
    filing_failed: bool = False
    matter_id: str | None = None
    fact_ids: list[str] = field(default_factory=list)
    commission_id: str | None = None
    job_id: str | None = None
    read_external: bool = False
    cards: list[Card] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)
    """本轮发现的要紧事（撞车等），收口时进注意力预算。"""
    outside_unavailable: bool = False
    """本轮要到外面查、却没接搜索或搜索用不了。"""
    searched: bool = False
    """本轮真到外面搜过。"""
    ledger_baseline: int = 0
    """开轮时账本里已有几样（可信上下文旁的外来记忆句柄）；之后再进的都算本轮碰过外来内容。"""
    scheduled: bool = False
    """没有主人消息的一轮（``ScheduledTurns.run``）：``message`` 不是主人的话，不当主人原话用。"""
    extension_known: set[str] = field(default_factory=set)
    """各扩展上下文块里说到的断言；收口核对出处时算「已知」。"""
    extension_tools: dict[str, tuple[StewardExtension, PlannerTool]] = field(
        default_factory=dict)
    """本轮最近一次给出的扩展工具归谁（``StewardExtensions.tools`` 写、``owns``/``handle`` 读）；
    放在本轮状态里，登记表实例被各轮共用时两轮的工具表也不串。"""

    @property
    def tainted(self) -> bool:
        """本轮是否碰过外来内容：读过外来内容，或开轮之后又有外来的东西进了账本。"""
        return self.read_external or self.ledger.count() > self.ledger_baseline

    def add_passive_external(self, obs: Observation) -> str:
        """把外部条目的元数据登记为句柄，不因「仅列清单未读正文」提前染毒。

        一旦调 ``read_external`` 读了正文或用 ``$ext`` 引用了外部值，仍按 CaMeL 与 Gate R1 染毒拦截。
        """
        handle = self.ledger.add(obs)
        self.ledger_baseline += 1
        return handle

    def label(self, trust: Trust) -> Label:
        """本隔间里这个可信度的标签（不在私人隔间时也落在本隔间，免得被隔间核对拒）。"""
        return Label(self.scope.compartment, trust)

    def labels(self, *extra: Label) -> tuple[Label, ...]:
        """本轮动手的标签：主人原话、用到的外来值的标签；碰过外来内容时再加外部（去重）。

        都按本轮的隔间造。
        """
        tail = (self.label("external"),) if self.tainted else ()
        return tuple(dict.fromkeys((self.label("owner"), *extra, *tail)))

    @property
    def butler_scope(self) -> Scope:
        """本轮管家自己动手（开委托、派工、留痕）用的作用域。"""
        return self.scope.as_actor(BUTLER)


def _where(exc: ValidationError) -> str:
    """校验错误的简述：字段路径与原因，不回显入参。"""
    return "；".join(f"{'.'.join(str(p) for p in e['loc']) or '(根)'}：{e['msg']}"
                    for e in exc.errors(include_input=False))


def _parse(model: type[_A], call: ToolCall) -> _A | str:
    """按模型校验工具参数；不合就交回给模型看的错误说明（不回显入参）。"""
    try:
        return model.model_validate(call.arguments or {})
    except ValidationError as exc:
        return f"{call.name} 的参数不合模式：{_where(exc)}。"


def _digest(payload: Any) -> str:
    """命令入参的短摘要（幂等键用，不放原文）。"""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def result_text(command: str, result: CommandResult) -> str:
    """命令结果给规划看的一句话：只有办没办成、id、撤回与理由，不回显交回的数据。"""
    if result.ok:
        ref = result.data.get("id")
        parts = [f"{command} 办成了"]
        if isinstance(ref, str):
            parts.append(f"id {ref}")
        if result.undo is not None:
            parts.append("可撤回")
        return "，".join(parts) + "。"
    if result.decision_id is None:
        # 没过闸门这一关的是处理函数自己拒的：它的原话可能带外来内容，规划只知道没办成
        return f"{command} 没办成。"
    return f"{command} 没办：{result.reason or '没说理由'}（判定 {result.decision_id}）。"


class TurnTools:
    """一轮管家的工具执行：归位、委托、派工、读外来内容、搜对话、命令目录里的命令。"""

    def __init__(self, *, docs: StewardDocuments, filing: Filing, actions: ButlerActions,
                 catalog: ToolCatalog, parser: ExternalParser,
                 commission: Callable[[], CommissionApi],
                 workshop: Callable[[], WorkshopApi], checks: TurnChecks,
                 mail: MailReading | None = None,
                 agenda_reading: AgendaReading | None = None,
                 reorganize: ReorganizeService | None = None,
                 extensions: Callable[[], StewardExtensions] | None = None,
                 research: bool = False) -> None:
        """注入文档读写、归位、派命令的入口、命令目录、解析器、委托、工坊与随动作的检查；
        ``mail`` 给读主人邮箱的 ``read_mail``（没有就不给这个工具）；``agenda_reading`` 给读主人
        事务与跟进的 ``read_agenda``（没有就不给）；``extensions`` 给管家扩展
        （没有时工具、领会结果与第一版逐字相同）；``research`` 是 ``research`` 段是否生效。"""
        self._docs = docs
        self._filing = filing
        self._actions = actions
        self._catalog = catalog
        self._parser = parser
        self._commission = commission
        self._workshop = workshop
        self._checks = checks
        self._mail = mail
        self._agenda_reading = agenda_reading
        self._reorganize = reorganize
        self._extensions = extensions
        self._research = research

    # ---- 每轮给哪些工具 ----

    def tools_for(self, state: TurnState, round_index: int) -> list[dict[str, Any]]:
        """第 0 轮只给领会；之后给命令目录、规划工具（委托、改魂提议、搜索按条件给）与扩展的工具。

        到点的一轮（``state.scheduled``）不领会，第 0 轮起就按之后的轮给；``web_search`` 按本轮
        领会（扩展可能用 ``limit_outside`` 降过）的 ``needs_outside`` 判。
        """
        if round_index == 0 and not state.scheduled:
            return [tool_spec(UNDERSTAND, needs_outside=False)]
        if state.intent is None and not state.scheduled:
            _log.warning("模型第一轮没给出合格的领会，按字面处理这一轮")
            state.intent = Intent.trivial(state.message.text)
        needs = state.intent is not None and state.intent.needs_outside != "none"
        tools = [*self._catalog.model_tools(),
                 *(tool_spec(name, needs_outside=needs) for name in self._names(state, needs))]
        if self._extensions is not None:
            tools.extend(self._extensions().tools(TurnHandle(state, self._actions)))
        return tools

    def _names(self, state: TurnState, needs: bool) -> list[str]:
        """第 1 轮起给的内置规划工具名（顺序与第一版相同）。"""
        names = [REPLY, READ_EXTERNAL, SEARCH_CONVERSATION, FOLLOW_UP_LATER]
        if state.commission_id is not None:
            names.append(DISPATCH_ARTISAN)
            if self._research:
                names.append(CONSULT_ARTISANS)
        if self._mail is not None and self._mail.available():
            names.append(READ_MAIL)
        if self._agenda_reading is not None:
            names.append(READ_AGENDA)
        if not state.tainted:
            names.extend((PROPOSE_SOUL, PROPOSE_PROFILE))
            if self._reorganize is not None:
                names.append(REORGANIZE_MEMORY)
        if needs:
            names.append(WEB_SEARCH)
        return names

    # ---- 领会之后：归位与委托 ----

    async def on_intent(self, state: TurnState, intent: Intent) -> str:
        """领会成功：先归位（代码做），再按 ``is_commission`` 开一件委托（一句话只开一个）；
        各扩展领会之后的文字逐行接在后面。

        同一条话重跑时，进度里已开的委托直接沿用，不再开。
        """
        state.intent = intent
        lines = [await self.file(state, intent)]
        if intent.is_commission and state.commission_id is None:
            opened = state.progress.get("commission")
            if opened is None:
                opened = (await self._commission().open(
                    state.butler_scope, intent.goal, source_message_id=state.message.id)).id
                await state.progress.put("commission", opened)
            state.commission_id = opened
            state.job_id = state.progress.get("job")
            lines.append(f"开了一件委托 {opened}；要派给匠人就调 dispatch_artisan。")
        if self._extensions is not None:
            lines.extend(await self._extensions().on_intent(TurnHandle(state, self._actions),
                                                            intent))
        return "\n".join(line for line in lines if line)

    async def file(self, state: TurnState, intent: Intent | None) -> str:
        """归位：事项 → 附件 → 事实 → 约定；只做一次。出错记日志、记下 ``filing_failed``。"""
        if state.filed:
            return ""
        state.filed = True
        try:
            return await self._file(state, intent)
        except PlatformError as exc:
            state.filing_failed = True
            _log.warning("归位出错（%s），消息 %s", exc.code, state.message.id)
            return f"归位出错（{exc.code}）：有些东西没收好，回复里照实告诉主人。"

    async def _file(self, state: TurnState, intent: Intent | None) -> str:
        """归位的各步，交回给规划看的小结；这条话已归过位（重跑）就沿用当时的结果。"""
        if state.progress.get(FILING_DONE) is not None:
            state.matter_id = state.progress.get("matter")
            state.fact_ids = state.progress.items("owner_fact")
            return "这句话的东西上次已经归好位了。"
        message = state.message
        facts = intent.facts if intent else []
        commitments = intent.commitments if intent else []
        organizations = intent.organizations if intent else []
        hint = intent.matter_hint if intent else None
        lines: list[str] = []
        if message.attachments or facts or commitments or hint:
            lines.append(await self._matter(state, hint))
        files = await self._filing.file_attachments(state.scope, message, state.matter_id,
                                                    state.progress)
        if facts:
            state.fact_ids = await self._filing.file_facts(
                state.scope, message, facts, tainted=state.tainted, progress=state.progress,
                matter_id=state.matter_id)
            for fid in state.fact_ids:
                await state.progress.put("owner_fact", fid, fid)
        org_names: list[str] = []
        if organizations:
            org_names, org_fact_ids = await self._filing.file_organizations(
                state.scope, message, organizations, matter_id=state.matter_id,
                tainted=state.tainted, progress=state.progress)
            for fid in org_fact_ids:
                if fid not in state.fact_ids:
                    state.fact_ids.append(fid)
                    await state.progress.put("owner_fact", fid, fid)
        recorded = await self._filing.file_commitments(state.scope, message, commitments,
                                                       state.matter_id, state.progress,
                                                       tainted=state.tainted)
        if files:
            lines.append(f"{len(files)} 份附件收进了资料库。")
        if facts:
            lines.append(f"记下了 {len(facts)} 条事实，"
                         f"其中 {len(state.fact_ids)} 条是主人原话里的。")
        if org_names:
            lines.append(f"已登记组织：{', '.join(org_names)}。")
        if commitments:
            lines.append(f"约定记下了 {len(recorded)}/{len(commitments)} 条。")
            if len(recorded) < len(commitments):
                state.filing_failed = True
        if not state.filing_failed:
            await state.progress.put(FILING_DONE, "1")
        return "\n".join(lines)

    async def _matter(self, state: TurnState, hint: str | None) -> str:
        """挑或建事项；建不成就不挂事项，照实说。"""
        try:
            state.matter_id = await self._filing.resolve_matter(
                state.scope, hint=hint, text=state.message.text, tainted=state.tainted,
                progress=state.progress)
        except MatterUnavailable:
            state.filing_failed = True
            _log.warning("事项没挑成也没建成，消息 %s 的东西先不挂事项", state.message.id)
            return "事项没建成，东西先收下、没挂到事项上。"
        return f"归到事项 {state.matter_id}（不用问主人怎么分类）。"

    # ---- 执行工具 ----

    async def execute(self, state: TurnState, call: ToolCall) -> str:
        """执行 ``understand``、``reply`` 以外的工具，交回给规划看的结果；扩展的工具交给扩展。"""
        if self._extensions is not None:
            extensions = self._extensions()
            turn = TurnHandle(state, self._actions)
            if extensions.owns(call.name, turn=turn):
                return await extensions.handle(turn, call)
        handlers: dict[str, Callable[[TurnState, ToolCall], Awaitable[str]]] = {
            READ_EXTERNAL: self._read_external,
            SEARCH_CONVERSATION: self._search,
            DISPATCH_ARTISAN: self._dispatch,
            FOLLOW_UP_LATER: self._checks.park,
            PROPOSE_SOUL: self._propose_soul,
            PROPOSE_PROFILE: self._propose_profile,
            WEB_SEARCH: self._checks.web_search,
        }
        if self._mail is not None:
            handlers[READ_MAIL] = self._mail.read
        if self._agenda_reading is not None:
            handlers[READ_AGENDA] = self._read_agenda
        if self._reorganize is not None:
            handlers[REORGANIZE_MEMORY] = self._reorganize_memory
        if self._research:
            handlers[CONSULT_ARTISANS] = self._consult
        handler = handlers.get(call.name, self._command)
        return await handler(state, call)

    async def _command(self, state: TurnState, call: ToolCall) -> str:
        """命令目录里的命令：外来引用换成值、标签如实合并，以管家身份过闸。

        入参先按命令的模式校验（不合只说哪个字段错在哪）；处理函数抛的平台错误只交回错误码，
        不交回原话。来源按入参是否逐字出自主人这句话定（``acting.origin_for``）；到点的一轮没有
        主人这句话，原话传 ``None``（与 ``TurnHandle.run`` 一致）。
        """
        command = self._catalog.command_of(call.name)
        if command is None:
            return f"没有工具 {call.name}。"
        payload, ext_labels = state.ledger.resolve(call.arguments or {})
        try:
            self._catalog.input_model(command).model_validate(payload)
        except ValidationError as exc:
            return f"{call.name} 的参数不合模式：{_where(exc)}。"
        labels = state.labels(*ext_labels)
        key = state.progress.idempotency_key(command, _digest(payload))
        try:
            result = await self._actions.run(state.scope, command, payload, labels=labels,
                                             owner_text=None if state.scheduled
                                             else state.message.text,
                                             idempotency_key=key)
        except (ModelNotConfigured, BudgetExceeded):
            raise
        except PlatformError as exc:
            _log.warning("命令 %s 出错（%s）", command, exc.code)
            return f"{command} 没办成（{exc.code}）。"
        await self._checks.after_command(state, command, payload, labels, result)
        return result_text(command, result)

    async def _read_agenda(self, state: TurnState, call: ToolCall) -> str:
        """读主人的待办、日程、提醒、事项、承诺、跟进或关注（只读，遵守 CaMeL）。"""
        assert self._agenda_reading is not None
        tz = await self._checks.timezone(state.scope)
        return await self._agenda_reading.read(state, call, timezone=tz)

    async def _reorganize_memory(self, state: TurnState, call: ToolCall) -> str:
        """按主人要求生成记忆与项目文档整理方案，或在未染毒时执行可撤回整理。"""
        assert self._reorganize is not None
        args = _parse(ReorganizeMemoryArgs, call)
        if isinstance(args, str):
            return args
        if state.tainted:
            return "这一轮读过外来内容，不能执行信息重新整理。"
        plan = await self._reorganize.plan(state.scope, instruction=args.instruction)
        if not plan.actions:
            return f"整理分析完成：{plan.summary}（无需调整任何条目）。"
        if not args.apply:
            lines = [f"整理预览：{plan.summary}，共 {len(plan.actions)} 项建议："]
            for idx, a in enumerate(plan.actions, 1):
                lines.append(f"{idx}. [{a.kind}] {a.reason or '调整实体分类/归属'}")
            return "\n".join(lines)
        outcome = await self._reorganize.apply(state.butler_scope, plan.actions)
        ok_n = len(outcome["applied"])
        fail_n = len(outcome["failed"])
        return f"已执行信息重新整理：完成 {ok_n} 项，跳过/失败 {fail_n} 项（均支持撤回）。"

    async def _read_external(self, state: TurnState, call: ToolCall) -> str:
        """交给解析器读一样外来的东西；之后本轮不再给改魂提议。"""
        args = _parse(ReadExternalArgs, call)
        if isinstance(args, str):
            return args
        state.read_external = True
        return await self._parser.read_into(state.ledger, state.scope, args.handle,
                                            args.question, commission_id=state.commission_id)

    async def _search(self, state: TurnState, call: ToolCall) -> str:
        """搜以前的对话：可信的给原文，外来的只给句柄，secret 不给。"""
        args = _parse(SearchConversationArgs, call)
        if isinstance(args, str):
            return args
        found = await self._docs.search(state.scope, args.q, limit=_SEARCH_LIMIT)
        lines: list[str] = []
        for m in found:
            if m.id == state.message.id or m.label.sensitivity == "secret":
                continue
            lines.append(self._search_line(state, m))
        if not lines:
            return "以前的对话里没搜到。"
        return "搜到以前的对话：\n" + "\n".join(lines)

    @staticmethod
    def _search_line(state: TurnState, m: Message) -> str:
        """一条搜到的消息：可信的给文字，外来的进账本只给句柄。"""
        who = "主人" if m.role == "owner" else "管家"
        if m.label.trust in _TRUSTED:
            return f"- [{m.at.date().isoformat()}] {who}：{m.text}"
        handle = state.ledger.add(Observation(
            source="steward.conversation", external_id=m.id, kind="message", summary=m.text,
            ref=f"steward.message/{m.id}", fetched_at=m.at, label=m.label))
        return (f"- [{m.at.date().isoformat()}] {who}的一条话含外来内容：{handle}"
                "（要看调 read_external）")

    async def _dispatch(self, state: TurnState, call: ToolCall) -> str:
        """把本轮的委托派给匠人；一轮只派一次，派出后委托走到 dispatched。

        交代带本轮如实的标签（``JobSpec.labels``）：碰过外来内容的一轮，或交代里出现外来句柄，
        标签里就有外部；工坊据此给成果取最严的标签，外来内容不会借派工变成主人的话。
        """
        args = _parse(DispatchArtisanArgs, call)
        if isinstance(args, str):
            return args
        if state.commission_id is None:
            return "这一轮没有委托，不能派工。"
        if state.job_id is not None:
            return f"这件委托本轮已经派出去了（{state.job_id}），不再重复派。"
        # 交代里抄了外来句柄：句柄背后的值不随交代走，但交代可能复述了外面的话，按外部标
        extra = (state.label("external"),) if _EXT_HANDLE.search(args.brief) else ()
        # research 段生效时匠人带上名片里声明的联网工具；关着时为空，与第一版逐字相同
        tools = await self._card_tools(state, (args.artisan_id,)) if self._research else ()
        job_id = await self._workshop().dispatch(state.butler_scope, JobSpec(
            artisan_id=args.artisan_id, brief=args.brief, commission_id=state.commission_id,
            matter_id=state.matter_id, labels=state.labels(*extra), tools=tools))
        state.job_id = job_id
        await state.progress.put("job", job_id)
        await self._commission().advance(
            state.butler_scope, state.commission_id,
            CommissionStep("dispatched", f"派给 {args.artisan_id}", ref=job_id))
        return f"已派给 {args.artisan_id}（派工 {job_id}），委托转为已派出。"

    async def _card_tools(self, state: TurnState, artisan_ids: tuple[str, ...]
                          ) -> tuple[WebTool, ...]:
        """这几位匠人名片上声明的联网工具的并集（按名册里出现的先后；不认识的匠人不贡献）。"""
        roster = {a.id: a for a in await self._workshop().artisans(state.butler_scope)}
        found = [t for aid in artisan_ids if aid in roster for t in roster[aid].tools]
        return tuple(dict.fromkeys(found))

    async def _consult(self, state: TurnState, call: ToolCall) -> str:
        """请 2–4 位匠人会诊本轮委托里的一个问题；一轮只开一场，开了委托记一步已派出。

        标签照 ``dispatch_artisan`` 的规则；联网工具取各参与者名片的并集（工坊派给每位时再取
        与其名片的交集）。工坊拒（人数、重复、不认识、交不了文字）时交回「会诊没开成」与原因。
        """
        args = _parse(ConsultArtisansArgs, call)
        if isinstance(args, str):
            return args
        if state.commission_id is None:
            return "这一轮没有委托，不能会诊。"
        opened = state.progress.get("consult")
        if opened is not None:
            return f"这件委托本轮已经开过会诊了（{opened}），不再重复开。"
        ids = tuple(args.artisan_ids)
        extra = (state.label("external"),) if _EXT_HANDLE.search(args.question) else ()
        try:
            consult_id = await self._workshop().consult(state.butler_scope, ConsultSpec(
                question=args.question, artisan_ids=ids, commission_id=state.commission_id,
                matter_id=state.matter_id, labels=state.labels(*extra),
                tools=await self._card_tools(state, ids)))
        except ValueError as exc:
            return f"会诊没开成：{exc}"
        await state.progress.put("consult", consult_id)
        state.cards.append(ConsultCard(consult_id, args.question, ids, "running"))
        await self._commission().advance(
            state.butler_scope, state.commission_id,
            CommissionStep("dispatched", f"请 {len(ids)} 位匠人会诊", ref=consult_id))
        return f"已请 {len(ids)} 位匠人会诊（会诊 {consult_id}），委托转为已派出。"

    async def _propose_soul(self, state: TurnState, call: ToolCall) -> str:
        """出一张改魂提议卡（不改魂）；读过外来内容的一轮不收，一轮只出一张。"""
        args = _parse(ProposeSoulArgs, call)
        if isinstance(args, str):
            return args
        if state.tainted:
            return "这一轮读过外来内容，不出改魂提议。"
        if any(isinstance(c, SoulProposalCard) for c in state.cards):
            return "这一轮已经出过一张改魂提议卡了。"
        state.cards.append(SoulProposalCard(args.summary, args.text))
        return "改魂提议卡已备好，主人点了才改。"

    async def _propose_profile(self, state: TurnState, call: ToolCall) -> str:
        """出一张改名字或对外名义的提议卡（不改档案）；碰过外来内容的一轮不收，一轮只出一张。

        名字与对外名义是主人的：管家不能直接改，主人点了卡（或在「更多」里填表）才改。
        """
        args = _parse(ProposeProfileArgs, call)
        if isinstance(args, str):
            return args
        if state.tainted:
            return "这一轮读过外来内容，不出改名字或对外名义的提议。"
        if any(isinstance(c, ProfileProposalCard) for c in state.cards):
            return "这一轮已经出过一张改名字或对外名义的提议卡了。"
        state.cards.append(ProfileProposalCard(args.summary, args.name, args.outward_mode))
        return "提议卡已备好，主人点了才改。"
