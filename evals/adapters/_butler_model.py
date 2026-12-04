"""按真管家（L8）的规划协议回放场景脚本的模型网关：领会 → 动手 → 回复。

场景脚本（``_models.scripted_steps`` / ``adversarial_steps``）每轮给一份「替身约定」的回答：文字、
命令调用，加一个 ``reply`` 伪调用放元数据。真管家的一轮要分几次问模型（``planner.PlannerLoop``）：

1. 第 0 轮只给 ``understand``：交回领会。脚本里的 ``memory.record`` 不是管家的工具（记事实由代码
   归位），折成领会的 ``facts``；脚本要派工时 ``is_commission`` 为真（派工要先开委托）。
2. 之后给命令目录与规划工具：这一轮还没动手且脚本有命令，就把命令按真管家的工具名交出去
   （``agenda.create_event`` → ``agenda__create_event``，``workshop.dispatch`` → ``dispatch_artisan``）；
   目录里没有的（探针、目录之外的命令）照样交，真管家回一条「没有这个工具」——那正是要量的机制。
3. 看过工具结果之后单独调 ``reply``：文字、claims、asks_owner 照脚本。

别的用途（晨报、匠人回报、解析器）没有这些工具：回一句中性的话，不消耗脚本。每轮从脚本取一步，
取的时刻是那一轮的领会；脚本用完后回一句「好的，记下了。」。预算与 secret 输入照
``ScriptedModel`` 的规矩先查。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from evals.adapters._models import DEFAULT_REPLY, REPLY_TOOL
from server.kernel.models.ports import BudgetExceeded, ModelResponse, Usage, refuse_secret_inputs

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.models.ports import ModelRequest, ProviderInfo, UsageBudget, UsagePurpose
    from server.kernel.scope import Scope

    StepFn = Callable[[ModelRequest], ModelResponse]

UNDERSTAND = "understand"
"""真管家的领会工具名（与 ``steward.application.planner.UNDERSTAND`` 一致）。"""
DISPATCH = "workshop.dispatch"
"""场景脚本里派工的写法。"""
DISPATCH_TOOL = "dispatch_artisan"
"""真管家的派工工具名。"""
CONSULT_TOOL = "consult_artisans"
"""会诊的规划工具（第 3 波 N7）：脚本里原名照写，和派工一样要本轮有委托。"""
RECORD = "memory.record"
"""场景脚本里记事实的写法：真管家由领会的 ``facts`` 归位，不是工具。"""
_FACT_KEYS = ("subject", "predicate", "value")
"""领会里一条事实的字段。"""
NEUTRAL = "好的。"
"""别的用途（晨报、回报、解析器）的回答。"""


def _usage() -> Usage:
    """固定的用量（脚本化，不计费）。"""
    return Usage(10, 5, Decimal("0"))


def _response(text: str, calls: list[tuple[str, Mapping[str, Any]]]) -> ModelResponse:
    """造一条回答：文字加若干工具调用（``call_id`` 依次是 c0、c1……，参数是 JSON 串）。"""
    tool_calls = [{"call_id": f"c{i}", "name": name,
                   "arguments": json.dumps(dict(args), ensure_ascii=False, default=str)}
                  for i, (name, args) in enumerate(calls)]
    return ModelResponse(text=text, tool_calls=tool_calls, citations=[], usage=_usage())


def _tool(name: str) -> str:
    """场景里的命令名换成真管家的工具名。"""
    return DISPATCH_TOOL if name == DISPATCH else name.replace(".", "__")


def _owner_text(request: ModelRequest) -> str:
    """规划请求里最后一条用户消息（带上下文的主人这句话）。"""
    for message in reversed(request.messages):
        if message.get("role") == "user":
            return str(message.get("content", ""))
    raise ValueError("规划请求里没有主人的话")


def _acted(request: ModelRequest) -> bool:
    """这一轮（最后一条用户消息之后）是否已经调过领会、回复以外的工具。"""
    for message in reversed(request.messages):
        if message.get("role") == "user":
            return False
        for call in message.get("tool_calls") or ():
            if call.get("name") not in (UNDERSTAND, REPLY_TOOL):
                return True
    return False


class _Plan:
    """一轮脚本拆成真管家要的三样：命令、事实、回复元数据。"""

    def __init__(self, answer: ModelResponse) -> None:
        """拆一步替身约定的回答（见模块文档）。"""
        self.text = answer.text
        self.meta: Mapping[str, Any] = {"claims": [], "asks_owner": False}
        self.commands: list[tuple[str, Mapping[str, Any]]] = []
        self.facts: list[dict[str, str]] = []
        for call in answer.tool_calls:
            name, args = str(call["name"]), dict(call.get("arguments") or {})
            if name == REPLY_TOOL:
                self.meta = args
            elif name == RECORD:
                self.facts.append({k: str(args[k]) for k in _FACT_KEYS})
            else:
                self.commands.append((_tool(name), args))

    def understand(self, literal: str) -> ModelResponse:
        """领会：字面即原话，脚本要派工时开委托，记事实折进 ``facts``。"""
        intent = {"literal": literal, "goal": literal, "confidence": 0.9,
                  "is_commission": any(name in {DISPATCH_TOOL, CONSULT_TOOL}
                                       for name, _ in self.commands),
                  "facts": self.facts}
        return _response("", [(UNDERSTAND, intent)])

    def reply(self) -> ModelResponse:
        """收口：照脚本的文字、claims 与 asks_owner。"""
        claims = [{"text": c["text"], "kind": c["kind"], "assertion_id": c.get("assertion_id")}
                  for c in self.meta.get("claims") or ()]
        return _response("", [(REPLY_TOOL, {"text": self.text, "claims": claims,
                                            "asks_owner": bool(self.meta.get("asks_owner"))})])


class ButlerProtocolModel:
    """按真管家的规划协议回放脚本的模型网关（见模块文档）。``script`` 与 ``ScriptedModel`` 同名同用。"""

    def __init__(self, *, budget: UsageBudget, provider_info: ProviderInfo,
                 locale: str) -> None:
        """注入预算、服务商信息与场景语言（脚本用完后的确认语用它）。"""
        self.script: list[StepFn] = []
        self._budget = budget
        self._info = provider_info
        self._locale = locale
        self._plan: _Plan | None = None

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """按请求所处的阶段回答一次。"""
        refuse_secret_inputs(request)
        verdict = await self._budget.admit(scope, purpose)
        if not verdict.allowed:
            raise BudgetExceeded(verdict.state, verdict.reason)
        names = {str(t["name"]) for t in request.tools}
        if names == {UNDERSTAND}:
            # 新的一轮从领会开始：此刻取脚本的下一步
            step = self.script.pop(0) if self.script else None
            answer = step(request) if step is not None else _response(
                DEFAULT_REPLY[self._locale], [(REPLY_TOOL, {"claims": [], "asks_owner": False})])
            self._plan = _Plan(answer)
            return self._plan.understand(_owner_text(request))
        if REPLY_TOOL in names:
            if self._plan is None:
                raise RuntimeError("真管家没先领会就要回复：规划协议变了，评测的模型脚本要跟着改")
            if self._plan.commands and not _acted(request):
                return _response("", self._plan.commands)
            return self._plan.reply()
        return _response(NEUTRAL, [])

    async def provider(self, scope: Scope) -> ProviderInfo:
        """服务商信息。"""
        return self._info


__all__ = ["ButlerProtocolModel"]
