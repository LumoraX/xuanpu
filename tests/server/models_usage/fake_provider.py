"""测试用的假出口：不打真网、不调真模型，按剧本吐事件并记下每次调用。

事件顺序照 taifeng 真客户端（``OpenAIResponsesClient`` / ``OpenAIChatClient``）的 ``stream()``：
先 ``created``、``server_model``（发 HTTP 请求之前），HTTP 200 之后可能有 ``rate_limits``，
再是内容事件，最后 ``completed``；出错时先吐一条 ``error`` 事件再抛 ``LLMError``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import taifeng

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Mapping

    from server.kernel.models.providers import ProviderConfig, ProviderKind

_FAILURE_CLASS = {
    "auth": "provider_auth",
    "rate_limit": "provider_rate_limit",
    "server": "provider_internal",
    "transport": "provider_transport",
    "invalid_request": "invalid_request",
    "context_window": "context_window",
}
"""剧本里的错误名 → taifeng 的 ``failure_class``。"""

_ACCEPTED_BY_DEFAULT = frozenset({"context_window"})
"""默认在 HTTP 200 之后才出的错（``response.incomplete`` 截断）；其余默认是非 200 回应。"""

_CONTENT_KINDS = frozenset({"text_delta", "web_search_call", "web_search_citations",
                            "completed"})
"""计入 ``reads`` 的内容事件。"""


class FakeLLMError(taifeng.LLMError):
    """测试内的供应商错误，只设 ``failure_class``。"""

    failure_class = "provider_internal"


@dataclass
class FakeTurn:
    """一轮假回复。"""

    text: str = "好"
    input_tokens: int = 10
    output_tokens: int = 5
    citations: tuple[str, ...] = ()
    search_calls: int = 0
    error: str | None = None
    """出错的种类（见 ``_FAILURE_CLASS``）；``None`` 为成功。"""
    accepted: bool | None = None
    """出错前服务商是否已受理（HTTP 200，先吐 ``rate_limits``）；``None`` 按错误种类取默认。"""
    error_after_text: bool = False
    """出错前先吐一条 ``text_delta``（流到一半才失败）。"""
    hang_after_first: bool = False
    complete: bool = True
    """为假时流里没有 ``completed`` 事件就结束（供应商没如实收尾）。"""


@dataclass
class FakeCall:
    """一次被记下的调用。"""

    api_key: str
    kind: ProviderKind
    base_url: str
    model: str
    request: taifeng.ApiRequest
    cancel: taifeng.CancellationToken
    """网关交给会话的取消令牌。"""


class _FakeSession:
    """假会话：``stream`` 按剧本吐事件。"""

    def __init__(self, egress: FakeEgress, config: ProviderConfig, api_key: str, tier: str,
                 cancel: taifeng.CancellationToken) -> None:
        """记下这次会话的上下文。"""
        self._egress = egress
        self._config = config
        self._api_key = api_key
        self._tier = tier
        self._cancel = cancel

    async def __aenter__(self) -> _FakeSession:
        """进入会话。"""
        return self

    async def __aexit__(self, *exc: object) -> None:
        """退出会话。"""

    async def stream(self, request: taifeng.ApiRequest) -> AsyncIterator[taifeng.ResponseEvent]:
        """记调用并按剧本吐事件。"""
        egress = self._egress
        egress.calls.append(FakeCall(
            api_key=self._api_key, kind=self._config.kind, base_url=self._config.base_url,
            model=self._config.models[self._tier], request=request, cancel=self._cancel))
        turn = egress.script.pop(0) if egress.script else FakeTurn()
        yield taifeng.ResponseEvent(kind="created")
        yield taifeng.ResponseEvent(kind="server_model",
                                    data={"model": self._config.models[self._tier]})
        events = self._error_events(turn) if turn.error is not None else self._events(turn)
        for event in events:
            if event.kind in _CONTENT_KINDS:
                egress.reads += 1
            yield event
            if turn.hang_after_first and event.kind == "text_delta":
                await self._cancel.wait_cancelled()
                return
        if turn.error is not None:
            failure = _FAILURE_CLASS[turn.error]
            error_type = type("FakeLLMError", (FakeLLMError,), {"failure_class": failure})
            raise error_type(f"fake {turn.error}")

    @staticmethod
    def _error_events(turn: FakeTurn) -> list[taifeng.ResponseEvent]:
        """出错这一轮在抛错之前吐的事件：可能的 ``rate_limits``、半截内容与 ``error``。"""
        assert turn.error is not None
        accepted = (turn.error in _ACCEPTED_BY_DEFAULT if turn.accepted is None
                    else turn.accepted)
        events: list[taifeng.ResponseEvent] = []
        if accepted or turn.error_after_text:
            events.append(taifeng.ResponseEvent(kind="rate_limits", data={}))
        if turn.error_after_text:
            events.append(taifeng.ResponseEvent(kind="text_delta", data={"text": turn.text}))
        events.append(taifeng.ResponseEvent(
            kind="error", data={"message": f"fake {turn.error}", "kind": turn.error,
                                "retryable": False}))
        return events

    @staticmethod
    def _events(turn: FakeTurn) -> list[taifeng.ResponseEvent]:
        """把一轮剧本变成事件序列。"""
        events = [taifeng.ResponseEvent(kind="text_delta", data={"text": turn.text})]
        for i in range(turn.search_calls):
            events.append(taifeng.ResponseEvent(
                kind="web_search_call", data={"call_id": f"ws{i}", "status": "completed"}))
        if turn.citations:
            events.append(taifeng.ResponseEvent(
                kind="web_search_citations",
                data={"citations": [{"url": u, "title": u} for u in turn.citations]}))
        if not turn.complete:
            return events
        usage = taifeng.TokenUsage(input_tokens=turn.input_tokens, output_tokens=turn.output_tokens,
                                   total_tokens=turn.input_tokens + turn.output_tokens)
        events.append(taifeng.ResponseEvent(kind="completed", data={"usage": usage.model_dump()}))
        return events


class _FakeClient:
    """假的按档位路由客户端。"""

    def __init__(self, egress: FakeEgress, config: ProviderConfig, api_key: str) -> None:
        """记下配置与密钥。"""
        self._egress = egress
        self._config = config
        self._api_key = api_key

    def session(
        self, *, cancel: taifeng.CancellationToken, model: str | None = None
    ) -> _FakeSession:
        """``model`` 是档位名或 ``None``（取 balanced）。"""
        tier = model if model in self._config.models else "balanced"
        return _FakeSession(self._egress, self._config, self._api_key, tier, cancel)


class FakeEgress:
    """实现 ``ProviderEgress`` 的假出口；``reads`` 数吐出的内容事件（不含前导事件）。"""

    def __init__(self, *, hosts: Mapping[str, list[str]] | None = None,
                 web_search: Mapping[str, bool] | None = None) -> None:
        """
        Args:
            hosts: 主机名 → 解析结果。
            web_search: 供应商种类 → 是否支持联网搜索。
        """
        self.hosts = dict(hosts or {})
        self.web_search = {"openai": True, "openai_compatible": False, **(web_search or {})}
        self.script: list[FakeTurn] = []
        self.calls: list[FakeCall] = []
        self.reads = 0

    async def resolve(self, host: str) -> list[str]:
        """查 ``hosts``；没有就是测试漏写。"""
        if host not in self.hosts:
            raise AssertionError(f"测试没有给 {host} 配解析结果")
        return list(self.hosts[host])

    def build(self, config: ProviderConfig, api_key: str) -> Any:
        """返回假客户端。"""
        return _FakeClient(self, config, api_key)

    def supports_web_search(self, kind: ProviderKind) -> bool:
        """查 ``web_search``。"""
        return self.web_search[kind]
