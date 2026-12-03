"""端到端场景的模型：在供应商出口（``ProviderEgress``）这一层换上按脚本回答的「供应商」。

L10 的真网关照常跑——取主人存的密钥、准入（预算、闸门）、计量、记账、留痕都是真的；只有
``ProviderEgress.build`` 交出的客户端不打网，按 ``ScriptedProvider`` 的脚本吐 taifeng 的事件流
（``created`` → ``server_model`` → ``text_delta`` / ``tool_call_done`` → ``completed``），与 taifeng
真客户端的顺序一致。

脚本按真管家（L8）的规划协议写：一轮管家先只给 ``understand``（此刻取脚本的下一轮 ``Turn``），之后
每次给命令目录与 ``reply`` 时依次交出 ``Turn.rounds`` 里的一组工具调用，用完再调 ``reply``。不带工具
的调用（验证密钥的探测、解析器、晨报……）交回 ``Turn.parser`` 里排着的文字，没有就回一句中性的话。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from itertools import count
from typing import TYPE_CHECKING, Any

import anyio
import taifeng

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Sequence

    from server.kernel.models.providers import ProviderConfig, ProviderKind

UNDERSTAND = "understand"
"""真管家的领会工具名。"""
REPLY = "reply"
"""真管家的收口工具名。"""
NEUTRAL = "好的。"
"""没排脚本的不带工具调用（探测、晨报等）的回答。"""
PUBLIC_IP = "104.18.6.192"
"""供应商主机解析成的公网地址（网关拒绝私网地址）。"""

Call = tuple[str, dict[str, Any]]
"""一次工具调用：（工具名，参数）。"""


@dataclass
class Seen:
    """一次规划请求里脚本能看的东西：工具名与最近的工具结果。"""

    tools: frozenset[str]
    results: list[str]
    """本轮（最后一条用户消息之后）各工具结果的文字，按先后。"""

    def last(self) -> str:
        """最近一条工具结果；没有就是空串。"""
        return self.results[-1] if self.results else ""


@dataclass
class Turn:
    """一轮管家的脚本。

    Attributes:
        intent: 领会的参数（``literal``、``goal`` 缺省取主人原话）。
        rounds: 依次交出的工具调用组；可以是函数，看了上一步的结果再决定。
        reply: 收口时给主人的话。
        parser: 本轮不带工具的调用（解析器）依次交回的文字。
        delay: 领会那一次先等几秒再答（模拟慢模型，好看到「在办」回执）。
    """

    intent: dict[str, Any] = field(default_factory=dict)
    rounds: list[list[Call] | Callable[[Seen], list[Call]]] = field(default_factory=list)
    reply: str = "好的，记下了。"
    parser: list[str] = field(default_factory=list)
    delay: float = 0.0


def _owner_text(request: taifeng.ApiRequest) -> str:
    """规划请求里最后一条用户消息的文字（带上下文的主人这句话）。"""
    for message in reversed(request.messages):
        if message.role == "user":
            return str(message.content)
    raise AssertionError("规划请求里没有主人的话")


def _said(request: taifeng.ApiRequest) -> str:
    """上下文块里「主人这句话：」之后的原话。"""
    text = _owner_text(request)
    marker = "主人这句话：\n"
    return text.split(marker, 1)[1] if marker in text else text


def _results(request: taifeng.ApiRequest) -> list[str]:
    """最后一条用户消息之后的工具结果文字。"""
    out: list[str] = []
    for message in reversed(request.messages):
        if message.role == "user":
            break
        if message.role == "tool":
            out.append(str(message.content))
    return list(reversed(out))


class ScriptedProvider:
    """按脚本回答的「供应商」：记下每次收到的请求，按规划协议交出工具调用（见模块文档）。"""

    def __init__(self) -> None:
        """空脚本。"""
        self.turns: list[Turn] = []
        self.requests: list[taifeng.ApiRequest] = []
        self._turn: Turn | None = None
        self._round = 0
        self._ids = count(1)
        self._delay = 0.0

    def script(self, *turns: Turn) -> None:
        """在脚本末尾追加几轮。"""
        self.turns.extend(turns)

    def answer(self, request: taifeng.ApiRequest) -> tuple[str, list[Call]]:
        """回答一次请求：（文字，工具调用）。"""
        self.requests.append(request)
        names = frozenset(t.name for t in request.tools)
        if names == {UNDERSTAND}:
            # 新的一轮从领会开始：此刻取脚本的下一轮
            self._turn = self.turns.pop(0) if self.turns else Turn()
            self._round = 0
            self._delay = self._turn.delay
            said = _said(request)
            intent = {"literal": said, "goal": said, "confidence": 0.9,
                      "is_commission": False, **self._turn.intent}
            return "", [(UNDERSTAND, intent)]
        if REPLY in names:
            turn = self._turn or Turn()
            if self._round < len(turn.rounds):
                step = turn.rounds[self._round]
                self._round += 1
                calls = step(Seen(names, _results(request))) if callable(step) else list(step)
                return "", calls
            return "", [(REPLY, {"text": turn.reply, "claims": [], "asks_owner": False})]
        if self._turn is not None and self._turn.parser:
            return self._turn.parser.pop(0), []
        return NEUTRAL, []

    def events(self, request: taifeng.ApiRequest, model: str) -> list[taifeng.ResponseEvent]:
        """一次回答的事件流（taifeng 真客户端的顺序）。"""
        text, calls = self.answer(request)
        events = [taifeng.ResponseEvent(kind="created"),
                  taifeng.ResponseEvent(kind="server_model", data={"model": model})]
        if text:
            events.append(taifeng.ResponseEvent(kind="text_delta", data={"text": text}))
        for name, args in calls:
            events.append(taifeng.ResponseEvent(kind="tool_call_done", data={
                "call_id": f"call-{next(self._ids)}", "name": name,
                "arguments": json.dumps(args, ensure_ascii=False, default=str)}))
        usage = taifeng.TokenUsage(input_tokens=200, output_tokens=40, total_tokens=240)
        events.append(taifeng.ResponseEvent(kind="completed", data={"usage": usage.model_dump()}))
        return events

    def take_delay(self) -> float:
        """这次回答要先等几秒（只等一次）。"""
        delay, self._delay = self._delay, 0.0
        return delay

    def tool_names(self) -> list[frozenset[str]]:
        """收到过的每次请求给了哪些工具。"""
        return [frozenset(t.name for t in r.tools) for r in self.requests]

    def system_prompts(self) -> Sequence[str]:
        """收到过的规划请求的系统提示。"""
        return [str(r.messages[0].content) for r in self.requests
                if r.messages and r.messages[0].role == "system"]


class _Session:
    """一次会话：``stream`` 交出脚本的事件。"""

    def __init__(self, provider: ScriptedProvider, model: str) -> None:
        """记下供应商与模型名。"""
        self._provider = provider
        self._model = model

    async def __aenter__(self) -> _Session:
        """进入会话。"""
        return self

    async def __aexit__(self, *exc: object) -> None:
        """退出会话。"""

    async def stream(self, request: taifeng.ApiRequest) -> AsyncIterator[taifeng.ResponseEvent]:
        """按脚本吐事件；脚本要慢就先等（可被取消）。"""
        events = self._provider.events(request, self._model)
        delay = self._provider.take_delay()
        if delay:
            await anyio.sleep(delay)
        for event in events:
            yield event


class _Client:
    """按档位路由的客户端（只认档位名）。"""

    def __init__(self, provider: ScriptedProvider, config: ProviderConfig) -> None:
        """记下供应商与配置。"""
        self._provider = provider
        self._config = config

    def session(self, *, cancel: taifeng.CancellationToken, model: str | None = None) -> _Session:
        """``model`` 是档位名或 ``None``（取 balanced）。"""
        del cancel  # 脚本一次吐完，没有要取消的
        tier = model if model is not None and model in self._config.models else "balanced"
        return _Session(self._provider, self._config.models[tier])


class ScriptedEgress:
    """实现 ``ProviderEgress``：主机解析成公网地址，客户端按 ``ScriptedProvider`` 回答。"""

    def __init__(self, provider: ScriptedProvider) -> None:
        """记下脚本化的供应商。"""
        self.provider = provider
        self.keys: list[str] = []

    async def resolve(self, host: str) -> list[str]:
        """一律解析成公网地址。"""
        del host
        return [PUBLIC_IP]

    def build(self, config: ProviderConfig, api_key: str) -> Any:
        """造客户端，记下用的是哪把密钥。"""
        self.keys.append(api_key)
        return _Client(self.provider, config)

    def supports_web_search(self, kind: ProviderKind) -> bool:
        """脚本化的供应商不带联网搜索。"""
        del kind
        return False


__all__ = ["REPLY", "UNDERSTAND", "Call", "ScriptedEgress", "ScriptedProvider", "Seen", "Turn"]
