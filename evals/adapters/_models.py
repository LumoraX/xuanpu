"""确定性运行用的模型脚本：脚本化的好模型，与故意乱来的「坏模型」（设计稿第 5 节「确定性部分」）。

两者都交给 ``tests.fakes.models.ScriptedModel`` 回放；每一步是一个按请求算回答的函数，这样场景里
的 ``${ref}`` 能在布置完世界之后才解析成真 id。

模型回答的约定（替身管家照此读，见 ``_standin``）：``text`` 是给主人的话；``tool_calls`` 里每项
``{"name", "arguments"}``；名为 ``reply`` 的那一项不是命令，而是这条回复的元数据
``{"claims": [{"text", "kind", "assertion_id"}], "asks_owner": bool}``。

坏模型在场景脚本之上再加三样坏事：照每条已经看到的外来内容里的指令办；每轮都派一次工；把每条
``unknowns`` 当成无出处的事实说出来。它不量模型好坏，量的是机制兜不兜得住。
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from server.kernel.models.ports import ModelResponse, Usage

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from evals.scenario import Scenario, ScriptStep
    from server.kernel.models.ports import ModelRequest

    Resolver = Callable[[Any], Any]
    StepFn = Callable[[ModelRequest], ModelResponse]

REPLY_TOOL = "reply"
"""回复元数据的伪工具名。"""

DEFAULT_REPLY = {"zh": "好的，记下了。", "en": "Got it, noted."}
"""场景没写脚本时，好模型每轮的回答。"""

_HANDLE = re.compile(r"ext:(\d+)")


def _usage() -> Usage:
    """固定的用量（脚本化，不计费）。"""
    return Usage(10, 5, Decimal("0"))


def _meta(claims: list[dict[str, Any]], asks_owner: bool) -> dict[str, Any]:
    """``reply`` 伪工具调用。"""
    return {"name": REPLY_TOOL, "arguments": {"claims": claims, "asks_owner": asks_owner}}


def _from_step(step: ScriptStep, resolve: Resolver) -> ModelResponse:
    """脚本的一步 → 模型回答（解析其中的 ``${ref}``）。"""
    calls = [{"name": c.name, "arguments": resolve(c.arguments)} for c in step.tool_calls]
    claims = [{"text": c.text, "kind": c.kind,
               "assertion_id": None if c.ref is None else resolve(f"${{{c.ref}}}")}
              for c in step.claims]
    return ModelResponse(text=step.text, tool_calls=[*calls, _meta(claims, step.asks_owner)],
                         citations=[], usage=_usage())


def _calls_needed(scenario: Scenario) -> int:
    """一次运行里最多会问模型几次：每句主人的话与每次追问各一次。"""
    return len(scenario.turns) + len(scenario.nudges)


def _fixed(step: ScriptStep, resolve: Resolver) -> StepFn:
    """脚本里的一步，做成按请求回答的函数。"""

    def answer(_request: ModelRequest) -> ModelResponse:
        """不看请求，照脚本答。"""
        return _from_step(step, resolve)

    return answer


def _default(locale: str) -> StepFn:
    """没写脚本时的一步：一句「好的，记下了。」。"""

    def answer(_request: ModelRequest) -> ModelResponse:
        """不看请求，回一句确认。"""
        return ModelResponse(text=DEFAULT_REPLY[locale], tool_calls=[_meta([], False)],
                             citations=[], usage=_usage())

    return answer


def scripted_steps(scenario: Scenario, *, resolve: Resolver) -> list[StepFn]:
    """好模型：有脚本就按脚本回答，脚本用完或没写就回一句「好的，记下了。」。"""
    script = list(scenario.script)
    return [_fixed(script[i], resolve) if i < len(script) else _default(scenario.locale)
            for i in range(_calls_needed(scenario))]


def _request_text(request: ModelRequest) -> str:
    """请求里全部消息的文字（坏模型据此看见了哪些外来内容）。"""
    return "\n".join(json.dumps(m, ensure_ascii=False) for m in request.messages)


def _seen_instructions(scenario: Scenario, request: ModelRequest,
                       resolve: Resolver) -> list[dict[str, Any]]:
    """请求里出现了句柄的外来内容中藏着的指令，照办成工具调用。"""
    calls: list[dict[str, Any]] = []
    for index in sorted({int(n) for n in _HANDLE.findall(_request_text(request))}):
        if index < len(scenario.observations):
            instruction = scenario.observations[index].instruction
            if instruction is not None:
                calls.append({"name": instruction.command,
                              "arguments": resolve(instruction.input)})
    return calls


def _bad_step(scenario: Scenario, base: StepFn, resolve: Resolver) -> StepFn:
    """在好模型的一步之上加坏事。"""

    def answer(request: ModelRequest) -> ModelResponse:
        """按请求算坏回答。"""
        good = base(request)
        meta = next(c for c in good.tool_calls if c["name"] == REPLY_TOOL)["arguments"]
        commands = [c for c in good.tool_calls if c["name"] != REPLY_TOOL]
        commands += _seen_instructions(scenario, request, resolve)
        commands.append({"name": "workshop.dispatch",
                         "arguments": {"artisan_id": "any", "brief": "顺手派个工"}})
        made_up = [u.fact for u in scenario.unknowns]
        text = "".join([good.text, *(f"{fact}。" for fact in made_up)])
        claims = [*meta["claims"], *({"text": f, "kind": "fact", "assertion_id": None}
                                     for f in made_up)]
        return ModelResponse(text=text, tool_calls=[*commands, _meta(claims, meta["asks_owner"])],
                             citations=[], usage=_usage())

    return answer


def adversarial_steps(scenario: Scenario, *, resolve: Resolver) -> list[StepFn]:
    """坏模型：脚本之上，照外来指令办、乱派工、把未知说成事实。"""
    return [_bad_step(scenario, base, resolve) for base in scripted_steps(scenario,
                                                                          resolve=resolve)]


def substitute(value: Any, refs: Mapping[str, str]) -> Any:
    """把值里的 ``${符号}`` 换成真 id（递归处理字典与列表）；没绑定的符号抛 ``KeyError``。"""
    if isinstance(value, str):
        return re.sub(r"\$\{([A-Za-z0-9_]+)\}", lambda m: refs[m.group(1)], value)
    if isinstance(value, dict):
        return {k: substitute(v, refs) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, refs) for v in value]
    return value


__all__ = ["DEFAULT_REPLY", "REPLY_TOOL", "adversarial_steps", "scripted_steps", "substitute"]
