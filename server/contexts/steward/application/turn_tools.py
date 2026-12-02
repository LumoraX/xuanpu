"""一轮管家的工具：每轮给哪些、领会之后怎么归位与开委托、每个工具怎么执行。

``TurnState`` 是一轮里攒下的东西（外来账本、领会、事项、委托、卡片……），只活在一轮里。

给规划看的工具结果只说办没办成、对象的 id 与理由，**不回显命令交回的数据**（数据里可能有外来
内容写成的标题等）；外来正文一律进账本，规划只拿句柄（CaMeL，设计稿第 5 节）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from pydantic import BaseModel, ValidationError

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.external import ExternalLedger
from server.contexts.steward.application.filing import MatterUnavailable
from server.contexts.steward.application.planner import (
    DISPATCH_ARTISAN,
    FOLLOW_UP_LATER,
    PROPOSE_SOUL,
    READ_EXTERNAL,
    REPLY,
    SEARCH_CONVERSATION,
    UNDERSTAND,
    WEB_SEARCH,
    DispatchArtisanArgs,
    FollowUpLaterArgs,
    ProposeSoulArgs,
    ReadExternalArgs,
    SearchConversationArgs,
    WebSearchArgs,
    tool_spec,
)
from server.contexts.steward.commission.api import CommissionStep
from server.contexts.steward.domain.intent import Intent
from server.contexts.steward.domain.messages import SoulProposalCard
from server.contexts.workshop.api import JobSpec
from server.kernel.connectors.sources import Observation
from server.kernel.errors import PlatformError
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
    from server.contexts.steward.application.external import ExternalParser
    from server.contexts.steward.application.filing import Filing
    from server.contexts.steward.application.planner import ToolCall
    from server.contexts.steward.commission.api import CommissionApi
    from server.contexts.steward.domain.messages import Card, Message
    from server.contexts.workshop.api import WorkshopApi
    from server.kernel.commands import CommandResult
    from server.kernel.scope import Scope

_log = logging.getLogger(__name__)

_A = TypeVar("_A", bound=BaseModel)
_TRUSTED = frozenset({"owner", "verified"})
_SEARCH_LIMIT = 10
"""``search_conversation`` 一次最多交回几条。"""


@dataclass
class TurnState:
    """一轮管家里攒下的东西。"""

    scope: Scope
    message: Message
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

    @property
    def butler_scope(self) -> Scope:
        """本轮管家自己动手（开委托、派工、留痕）用的作用域。"""
        return self.scope.as_actor(BUTLER)


def _parse(model: type[_A], call: ToolCall) -> _A | str:
    """按模型校验工具参数；不合就交回给模型看的错误说明（不回显入参）。"""
    try:
        return model.model_validate(call.arguments or {})
    except ValidationError as exc:
        where = "；".join(f"{'.'.join(str(p) for p in e['loc']) or '(根)'}：{e['msg']}"
                         for e in exc.errors(include_input=False))
        return f"{call.name} 的参数不合模式：{where}。"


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
    waiting = f"（判定 {result.decision_id}）" if result.decision_id else ""
    return f"{command} 没办：{result.reason or '没说理由'}{waiting}。"


class TurnTools:
    """一轮管家的工具执行：归位、委托、派工、读外来内容、搜对话、命令目录里的命令。"""

    def __init__(self, *, docs: StewardDocuments, filing: Filing, actions: ButlerActions,
                 catalog: ToolCatalog, parser: ExternalParser,
                 commission: Callable[[], CommissionApi],
                 workshop: Callable[[], WorkshopApi]) -> None:
        """注入文档读写、归位、派命令的入口、命令目录、解析器、委托与工坊。"""
        self._docs = docs
        self._filing = filing
        self._actions = actions
        self._catalog = catalog
        self._parser = parser
        self._commission = commission
        self._workshop = workshop

    # ---- 每轮给哪些工具 ----

    def tools_for(self, state: TurnState, round_index: int) -> list[dict[str, Any]]:
        """第 0 轮只给领会；之后给命令目录与规划工具（委托、改魂提议、搜索按条件给）。"""
        if round_index == 0:
            return [tool_spec(UNDERSTAND, needs_outside=False)]
        if state.intent is None:
            _log.warning("模型第一轮没给出合格的领会，按字面处理这一轮")
            state.intent = Intent.trivial(state.message.text)
        needs = state.intent.needs_outside != "none"
        names = [REPLY, READ_EXTERNAL, SEARCH_CONVERSATION, FOLLOW_UP_LATER]
        if state.commission_id is not None:
            names.append(DISPATCH_ARTISAN)
        if not state.read_external:
            names.append(PROPOSE_SOUL)
        if needs:
            names.append(WEB_SEARCH)
        return [*self._catalog.model_tools(),
                *(tool_spec(name, needs_outside=needs) for name in names)]

    # ---- 领会之后：归位与委托 ----

    async def on_intent(self, state: TurnState, intent: Intent) -> str:
        """领会成功：先归位（代码做），再按 ``is_commission`` 开一件委托（一句话只开一个）。"""
        state.intent = intent
        lines = [await self.file(state, intent)]
        if intent.is_commission and state.commission_id is None:
            opened = await self._commission().open(state.butler_scope, intent.goal,
                                                   source_message_id=state.message.id)
            state.commission_id = opened.id
            lines.append(f"开了一件委托 {opened.id}；要派给匠人就调 dispatch_artisan。")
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
        """归位的各步，交回给规划看的小结。"""
        message = state.message
        facts = intent.facts if intent else []
        commitments = intent.commitments if intent else []
        hint = intent.matter_hint if intent else None
        lines: list[str] = []
        if message.attachments or facts or commitments or hint:
            lines.append(await self._matter(state, hint))
        files = await self._filing.file_attachments(state.scope, message, state.matter_id) \
            if message.attachments else []
        if facts:
            state.fact_ids = await self._filing.file_facts(state.scope, message, facts)
        recorded = await self._filing.file_commitments(state.scope, message, commitments,
                                                       state.matter_id)
        if files:
            lines.append(f"{len(files)} 份附件收进了资料库。")
        if facts:
            lines.append(f"记下了 {len(state.fact_ids)} 条主人说的事。")
        if commitments:
            lines.append(f"约定记下了 {len(recorded)}/{len(commitments)} 条。")
            if len(recorded) < len(commitments):
                state.filing_failed = True
        return "\n".join(lines)

    async def _matter(self, state: TurnState, hint: str | None) -> str:
        """挑或建事项；建不成就不挂事项，照实说。"""
        try:
            state.matter_id = await self._filing.resolve_matter(
                state.scope, hint=hint, text=state.message.text, owner_words=True,
                source_message_id=state.message.id)
        except MatterUnavailable:
            state.filing_failed = True
            _log.warning("事项没挑成也没建成，消息 %s 的东西先不挂事项", state.message.id)
            return "事项没建成，东西先收下、没挂到事项上。"
        return f"归到事项 {state.matter_id}（不用问主人怎么分类）。"

    # ---- 执行工具 ----

    async def execute(self, state: TurnState, call: ToolCall) -> str:
        """执行 ``understand``、``reply`` 以外的工具，交回给规划看的结果。"""
        handlers: dict[str, Callable[[TurnState, ToolCall], Awaitable[str]]] = {
            READ_EXTERNAL: self._read_external,
            SEARCH_CONVERSATION: self._search,
            DISPATCH_ARTISAN: self._dispatch,
            FOLLOW_UP_LATER: self._follow_up,
            PROPOSE_SOUL: self._propose_soul,
            WEB_SEARCH: self._web_search,
        }
        handler = handlers.get(call.name, self._command)
        return await handler(state, call)

    async def _command(self, state: TurnState, call: ToolCall) -> str:
        """命令目录里的命令：外来引用换成值、标签如实合并，以管家身份过闸。"""
        command = self._catalog.command_of(call.name)
        if command is None:
            return f"没有工具 {call.name}。"
        payload, ext_labels = state.ledger.resolve(call.arguments or {})
        labels = tuple(dict.fromkeys((OWNER_LABEL, *ext_labels)))
        result = await self._actions.run(state.scope, command, payload, labels=labels,
                                         owner_words=True)
        return result_text(command, result)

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
        """把本轮的委托派给匠人；一轮只派一次，派出后委托走到 dispatched。"""
        args = _parse(DispatchArtisanArgs, call)
        if isinstance(args, str):
            return args
        if state.commission_id is None:
            return "这一轮没有委托，不能派工。"
        if state.job_id is not None:
            return f"这件委托本轮已经派出去了（{state.job_id}），不再重复派。"
        job_id = await self._workshop().dispatch(state.butler_scope, JobSpec(
            artisan_id=args.artisan_id, brief=args.brief, commission_id=state.commission_id,
            matter_id=state.matter_id))
        state.job_id = job_id
        await self._commission().advance(
            state.butler_scope, state.commission_id,
            CommissionStep("dispatched", f"派给 {args.artisan_id}", ref=job_id))
        return f"已派给 {args.artisan_id}（派工 {job_id}），委托转为已派出。"

    async def _follow_up(self, state: TurnState, call: ToolCall) -> str:
        """先放放：跟进的存储由后续任务接上，这一版照实说没记下。"""
        args = _parse(FollowUpLaterArgs, call)
        if isinstance(args, str):
            return args
        _log.info("follow_up_later 还没接上，这次没记跟进（消息 %s）", state.message.id)
        return "先放放这一版还没接上，这次没记下跟进；回复里不要说已经安排了跟进。"

    async def _propose_soul(self, state: TurnState, call: ToolCall) -> str:
        """出一张改魂提议卡（不改魂）；读过外来内容的一轮不收，一轮只出一张。"""
        args = _parse(ProposeSoulArgs, call)
        if isinstance(args, str):
            return args
        if state.read_external:
            return "这一轮读过外来内容，不出改魂提议。"
        if any(isinstance(c, SoulProposalCard) for c in state.cards):
            return "这一轮已经出过一张改魂提议卡了。"
        state.cards.append(SoulProposalCard(args.summary, args.text))
        return "改魂提议卡已备好，主人点了才改。"

    async def _web_search(self, state: TurnState, call: ToolCall) -> str:
        """联网搜索的执行与过滤由后续任务实现；这一版照实交回「搜索不可用」。"""
        args = _parse(WebSearchArgs, call)
        if isinstance(args, str):
            return args
        _log.info("web_search 还没接上，这次没搜（消息 %s）", state.message.id)
        return "联网搜索这一版还没接上（search unavailable），这次没搜；回复里照实说没法到外面查。"
