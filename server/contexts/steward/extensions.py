"""管家扩展点（W3-0 契约稿第 6.1 节）：第 3 波各线只往这里登记，不再改管家的热点文件。

一个扩展（``StewardExtension``）能给管家四样东西：接在规划规则后面的几行、第 1 轮起每轮的规划工具、
规划上下文里的一块可信的行、领会之后接在 ``understand`` 结果后面的一段文字。扩展经 ``TurnHandle``
碰一轮里的东西（标签、卡片、外来账本、派命令、本轮进度、降外出、加候选），不 import ``turn_tools``。

机制由本模块保证（契约测试覆盖）：

- 工具名必须以「<扩展名>_」开头、合 ``TOOL_NAME``，不撞内置工具、不互相撞名，否则 ``ValueError``；
- 工具入参先按 ``input_model`` 校验，不合只回哪个字段错在哪，不调扩展的 ``handle``；
- 扩展 ``handle`` 抛 ``PlatformError`` 化成给模型看的一句（只带错误码），``ModelNotConfigured``、
  ``BudgetExceeded`` 照常往外抛；
- ``ContextLines`` 只许可信（``owner``、``verified``）且不是 ``secret`` 的数据，至多 12 行、每行至多
  200 字，否则 ``ValueError``（扩展写错了；规划只看可信数据，CaMeL）；
- 一个扩展的 ``context`` 抛 ``PlatformError`` 或 ``TimeoutError``：这块不进上下文，记一条只含扩展名与
  错误码的 WARNING，这一轮照常（有意的降级，留了日志，不是吞错）；其余异常照常往外抛。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, get_args

from pydantic import BaseModel, ValidationError

from server.contexts.steward.domain.attention import ConcernKind
from server.contexts.steward.domain.messages import DecisionCard
from server.kernel.errors import PlatformError
from server.kernel.models.ports import BudgetExceeded, ModelNotConfigured

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.contexts.steward.application.acting import ButlerActions
    from server.contexts.steward.application.planner import ToolCall
    from server.contexts.steward.application.turn_tools import TurnState
    from server.contexts.steward.domain.attention import Candidate
    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.domain.messages import Card
    from server.kernel.commands import CommandResult
    from server.kernel.connectors.sources import Observation
    from server.kernel.gate.ports import SilenceIntent
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)

TOOL_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
"""扩展工具名（与扩展名）的形状。"""
MAX_CONTEXT_LINES = 12
"""一块上下文至多几行。"""
MAX_LINE = 200
"""上下文每行至多几个字；候选摘要同此上限。"""
BUILTIN_TOOLS = frozenset({
    "understand", "reply", "read_external", "read_mail", "web_search", "search_conversation",
    "dispatch_artisan", "follow_up_later", "propose_soul", "propose_profile", "consult_artisans",
})
"""管家内置的规划工具名；扩展工具撞名抛 ``ValueError``。"""

_TRUSTED = frozenset({"owner", "verified"})
_CONCERN_KINDS = frozenset(get_args(ConcernKind))


@dataclass(frozen=True)
class PlannerTool:
    """扩展给规划的一个工具。

    Attributes:
        name: 必须以「<扩展名>_」开头，合 ``TOOL_NAME``。
        description: 中文，给模型看。
        input_model: 入参模型（``extra="forbid"``）。
    """

    name: str
    description: str
    input_model: type[BaseModel]


@dataclass(frozen=True)
class ContextLines:
    """扩展给规划上下文的一块可信的行（不在构造时校验，由 ``StewardExtensions.context`` 查）。

    Attributes:
        title: 小标题，如「关系版图」「生效的长期授权」。
        lines: 至多 12 行，每行至多 200 字。
        labels: 这些行出自的数据的标签：只许 ``trust`` 是 owner 或 verified、不是 secret。
        assertion_ids: 行里说到的断言；收口核对出处时算「已知」。
    """

    title: str
    lines: tuple[str, ...]
    labels: tuple[Label, ...]
    assertion_ids: tuple[str, ...] = ()


def _digest(payload: Any) -> str:
    """命令入参的短摘要（幂等键用，不放原文；与 ``turn_tools`` 的算法相同）。"""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _where(exc: ValidationError) -> str:
    """校验错误的简述：字段路径与原因，不回显入参。"""
    return "；".join(f"{'.'.join(str(p) for p in e['loc']) or '(根)'}：{e['msg']}"
                    for e in exc.errors(include_input=False))


class TurnHandle:
    """一轮里扩展能碰的东西（包着 ``TurnState``）；``extension`` 定 ``remember`` 的键前缀。"""

    def __init__(self, state: TurnState, actions: ButlerActions, *,
                 extension: str = "") -> None:
        """注入本轮状态、管家派命令的入口与扩展名（空的只用于内置调用，不能 ``remember``）。"""
        self._state = state
        self._actions = actions
        self._extension = extension

    def for_extension(self, name: str) -> TurnHandle:
        """同一轮、换成某个扩展的把手（``remember``、``recall`` 的前缀随之变）。"""
        return TurnHandle(self._state, self._actions, extension=name)

    # ---- 只读的本轮信息 ----

    @property
    def scope(self) -> Scope:
        """本轮的作用域。"""
        return self._state.scope

    @property
    def butler_scope(self) -> Scope:
        """本轮管家自己动手用的作用域。"""
        return self._state.butler_scope

    @property
    def scheduled(self) -> bool:
        """是否没有主人消息的一轮（``ScheduledTurns.run``）。"""
        return self._state.scheduled

    @property
    def message_id(self) -> str:
        """本轮那条消息的 id；到点的一轮是 ``source``。"""
        return self._state.message.id

    @property
    def owner_text(self) -> str:
        """本轮主人这句话；到点的一轮为 ``""``（不伪造主人的话）。"""
        return "" if self._state.scheduled else self._state.message.text

    @property
    def intent(self) -> Intent | None:
        """本轮的领会；没领会（或到点的一轮）为 None。"""
        return self._state.intent

    @property
    def commission_id(self) -> str | None:
        """本轮的委托。"""
        return self._state.commission_id

    @property
    def matter_id(self) -> str | None:
        """本轮归到的事项。"""
        return self._state.matter_id

    @property
    def tainted(self) -> bool:
        """本轮是否碰过外来内容。"""
        return self._state.tainted

    # ---- 动手 ----

    def labels(self, *extra: Label) -> tuple[Label, ...]:
        """本轮动手的标签（同 ``TurnState.labels``）。"""
        return self._state.labels(*extra)

    def add_card(self, card: Card) -> None:
        """往本轮回复里加一张卡片。"""
        self._state.cards.append(card)

    def add_external(self, observation: Observation) -> str:
        """外来的东西进本轮外来账本，交回句柄 ``ext:n``（给模型的只能是句柄）。"""
        return self._state.ledger.add(observation)

    def resolve(self, arguments: Mapping[str, Any]) -> tuple[dict[str, Any], tuple[Label, ...]]:
        """把参数里的外来引用换成值，交回换好的参数与用到的标签。

        Raises:
            InvalidRequestError: 引用不认识。
        """
        payload, labels = self._state.ledger.resolve(dict(arguments))
        return dict(payload), labels

    async def run(self, command: str, payload: Mapping[str, Any], *,
                  labels: Sequence[Label], on_silence: SilenceIntent | None = None
                  ) -> CommandResult:
        """经 ``ButlerActions`` 以管家身份派一条命令；停在门前时自动加一张等我卡。

        主人原话与 ``evidence_ref`` 是本轮主人这句话（到点的一轮一律 None，来源只能是管家拟的）；
        幂等键按本轮进度与入参摘要。平台错误照常往外抛（``StewardExtensions.handle`` 化成一句）。
        """
        state = self._state
        own = not state.scheduled
        key = state.progress.idempotency_key(command, _digest(dict(payload)))
        result = await self._actions.run(
            state.scope, command, payload, labels=labels,
            owner_text=state.message.text if own else None, idempotency_key=key,
            evidence_ref=state.message.id if own else None, on_silence=on_silence)
        if result.waiting and result.decision_id is not None:
            state.cards.append(_decision_card(result, on_silence))
        return result

    async def remember(self, key: str, value: str) -> None:
        """记进本轮进度，键是「<扩展名>:<key>」（重跑时据此不重复动手）。

        Raises:
            ValueError: 这个把手没绑扩展名（内置调用不该用它记东西）。
        """
        await self._state.progress.put(self._prefix(), value, key)

    def recall(self, key: str) -> str | None:
        """取本扩展在本轮进度里记过的值；没有为 None。"""
        return self._state.progress.get(self._prefix(), key)

    def limit_outside(self) -> None:
        """把本轮领会的 ``needs_outside`` 降成 ``none``（只降不升，可重复调；没领会时什么都不做）。"""
        intent = self._state.intent
        if intent is not None:
            self._state.intent = intent.model_copy(update={"needs_outside": "none"})

    def add_candidate(self, candidate: Candidate) -> None:
        """加一条本轮的要紧事，收口时照常过注意力预算（只进回报，不进规划上下文）。

        Raises:
            ValueError: 摘要不是 1–200 字，或种类不是 ``ConcernKind`` 之一。
        """
        if not 1 <= len(candidate.summary) <= MAX_LINE:
            raise ValueError(f"候选摘要须为 1–{MAX_LINE} 字")
        if candidate.kind not in _CONCERN_KINDS:
            raise ValueError(f"候选种类不认识：{candidate.kind!r}")
        self._state.candidates.append(candidate)

    def _bind_tools(self, owned: dict[str, tuple[StewardExtension, PlannerTool]]) -> None:
        """记下本轮最近一次给出的扩展工具归谁（只给 ``StewardExtensions`` 用）。"""
        self._state.extension_tools = owned

    def _owned_tools(self) -> Mapping[str, tuple[StewardExtension, PlannerTool]]:
        """本轮最近一次给出的扩展工具归谁（只给 ``StewardExtensions`` 用）。"""
        return self._state.extension_tools

    def _prefix(self) -> str:
        """``remember`` 的种类前缀（扩展名）。"""
        if not self._extension:
            raise ValueError("没绑扩展名的把手不能记进度")
        return self._extension


def _decision_card(result: CommandResult, on_silence: SilenceIntent | None) -> DecisionCard:
    """停在门前的命令结果 → 等我卡（等到几点、拟稿引用取自 ``result.data``）。"""
    raw_until = result.data.get("wait_until")
    draft_ref = result.data.get("draft_ref")
    return DecisionCard(
        result.decision_id or "", result.reason or "",
        wait_until=datetime.fromisoformat(raw_until) if isinstance(raw_until, str) else None,
        on_silence=on_silence,
        draft_ref=draft_ref if isinstance(draft_ref, str) else None)


class ScheduledTurns(Protocol):
    """没有主人消息时让管家办一件委托（真实现：``TurnRunner.run_scheduled``）。"""

    async def run(self, scope: Scope, *, commission_id: str, brief: str, source: str,
                  labels: Sequence[Label]) -> None:
        """办一件到点的事；同一 ``source`` 办完再调是空操作。"""
        ...


class StewardExtension(Protocol):
    """一个管家扩展（outbound、grants、silence、inquiry、relation_map……）。"""

    name: str

    def rules(self) -> str:
        """接在规划规则后面的几行；没有就交回 ``""``。"""
        ...

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """第 1 轮起每轮问一次的规划工具。"""
        ...

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """执行本扩展的一个工具，交回给模型看的结果（不得含外来原文）。"""
        ...

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """规划上下文里的一块可信的行；没有就交回 None。"""
        ...

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """领会之后接在 ``understand`` 结果后面的文字；没有就交回 None。"""
        ...


def _check_block(name: str, block: ContextLines) -> None:
    """一块上下文的规则：至少带一个标签（出处），只许可信、非 secret，至多 12 行、每行至多 200 字。

    Raises:
        ValueError: 不合规则（扩展写错了）。
    """
    if not block.labels:
        # 没有出处就判不了可不可信：不当成可信放进系统提示
        raise ValueError(f"扩展 {name} 的上下文要带出处标签")
    for label in block.labels:
        if label.trust not in _TRUSTED or label.sensitivity == "secret":
            raise ValueError(f"扩展 {name} 的上下文只许可信、非 secret 的数据")
    if len(block.lines) > MAX_CONTEXT_LINES:
        raise ValueError(f"扩展 {name} 的上下文至多 {MAX_CONTEXT_LINES} 行")
    if any(len(line) > MAX_LINE for line in block.lines):
        raise ValueError(f"扩展 {name} 的上下文每行至多 {MAX_LINE} 字")


class StewardExtensions:
    """登记好的管家扩展（按名字排序）：拼规则、给工具、分派工具调用、收上下文与领会文字。"""

    def __init__(self, extensions: Sequence[StewardExtension]) -> None:
        """按 ``name`` 排序登记。

        Raises:
            ValueError: 扩展名重复或不合 ``TOOL_NAME``。
        """
        ordered = sorted(extensions, key=lambda ext: ext.name)
        names = [ext.name for ext in ordered]
        if len(set(names)) != len(names):
            raise ValueError(f"扩展名重复：{names}")
        for name in names:
            if not TOOL_NAME.fullmatch(name):
                raise ValueError(f"扩展名不合形状：{name!r}")
        # 实例只存登记好的扩展，没有每轮可变的状态：哪个工具归谁放在本轮状态里（各轮共用一个
        # 登记表时，两位主人的两轮并发也不会互相覆盖工具表，红线 2）
        self._extensions = tuple(ordered)

    def rules(self) -> str:
        """各扩展非空的规则按名字顺序用换行拼起来。"""
        return "\n".join(r for ext in self._extensions if (r := ext.rules()))

    def tools(self, turn: TurnHandle) -> list[dict[str, Any]]:
        """这一轮各扩展的工具描述 ``{"name", "description", "input_schema"}``；谁归谁记进本轮状态。

        Raises:
            ValueError: 工具名缺「<扩展名>_」前缀、不合 ``TOOL_NAME``、撞内置名或互相撞名。
        """
        owned: dict[str, tuple[StewardExtension, PlannerTool]] = {}
        for ext in self._extensions:
            for tool in ext.planner_tools(turn.for_extension(ext.name)):
                _check_tool(ext.name, tool.name, owned)
                owned[tool.name] = (ext, tool)
        turn._bind_tools(owned)
        return [{"name": t.name, "description": t.description,
                 "input_schema": t.input_model.model_json_schema()}
                for _, t in owned.values()]

    def owns(self, tool: str, *, turn: TurnHandle) -> bool:
        """这个工具名是否是本轮最近一次 ``tools()`` 给出的扩展工具（只看 ``turn`` 这一轮）。"""
        return tool in turn._owned_tools()

    async def handle(self, turn: TurnHandle, call: ToolCall) -> str:
        """分派一个扩展工具：先校验入参，再交给扩展；平台错误化成一句（只带错误码）。

        Raises:
            ModelNotConfigured, BudgetExceeded: 照常往外抛。
        本轮没给出的工具名（含别的轮给出的）不执行，交回「没有工具」。
        """
        found = turn._owned_tools().get(call.name)
        if found is None:
            return f"没有工具 {call.name}。"
        ext, tool = found
        try:
            args = tool.input_model.model_validate(call.arguments or {})
        except ValidationError as exc:
            return f"{call.name} 的参数不合模式：{_where(exc)}。"
        try:
            return await ext.handle(turn.for_extension(ext.name), call.name, args)
        except (ModelNotConfigured, BudgetExceeded):
            raise
        except PlatformError as exc:
            _log.warning("扩展 %s 的工具 %s 出错（%s）", ext.name, call.name, exc.code)
            return f"{call.name} 没办成（{exc.code}）。"

    async def context(self, scope: Scope, owner_text: str) -> list[ContextLines]:
        """各扩展的上下文块（按名字顺序）；某块出平台错误或超时就不进，记 WARNING。

        Raises:
            ValueError: 某块不合 ``ContextLines`` 的规则。
        """
        blocks: list[ContextLines] = []
        for ext in self._extensions:
            try:
                block = await ext.context(scope, owner_text)
            except PlatformError as exc:
                _log.warning("扩展 %s 的上下文没取到（%s），这一轮不带它", ext.name, exc.code)
                continue
            except TimeoutError:
                _log.warning("扩展 %s 的上下文没取到（timeout），这一轮不带它", ext.name)
                continue
            if block is None:
                continue
            _check_block(ext.name, block)
            blocks.append(block)
        return blocks

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> list[str]:
        """各扩展领会之后的文字（按名字顺序，跳过 None）。"""
        texts: list[str] = []
        for ext in self._extensions:
            text = await ext.on_intent(turn.for_extension(ext.name), intent)
            if text is not None:
                texts.append(text)
        return texts


def _check_tool(extension: str, name: str,
                owned: Mapping[str, tuple[StewardExtension, PlannerTool]]) -> None:
    """扩展工具名的规则。

    扩展工具名一律不许含 ``__``：命令目录的工具名是 ``<上下文>__<命令>``（``acting.tool_name``），
    扩展名与上下文同名时（如 ``agenda``）就能造出 ``agenda__create_todo`` 抢在命令目录之前被扩展处理。
    只看形状，不必在登记时拿到命令目录，也挡得住以后新加的命令。

    Raises:
        ValueError: 缺前缀、不合形状、含 ``__``、撞内置名或与已有的撞名。
    """
    if not name.startswith(f"{extension}_") or not TOOL_NAME.fullmatch(name) or "__" in name:
        raise ValueError(f"扩展 {extension} 的工具名不合规则：{name!r}")
    if name in BUILTIN_TOOLS or name in owned:
        raise ValueError(f"扩展工具名撞名：{name!r}")
