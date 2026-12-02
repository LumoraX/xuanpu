"""匠人的模型适配器：把 taifeng 引擎的模型调用转给玄圃的模型网关（红线 3）。

引擎只认 ``taifeng.ModelClient``；匠人不能自己连服务商，每次调用都要经
``ModelGateway.complete`` 过预算与闸门、记用量，用途固定是 ``UsagePurpose.ARTISAN``，
带派工的 ``commission_id`` 与输入的标签，作用域是调度器给的匠人作用域（不是主人本人）。

第一版不做流式：网关一次性交回整条回答，适配器再按序交出 ``text_delta``、每个工具调用
一条 ``tool_call_done``，最后 ``completed``。网关抛的 ``ModelError`` 原样抛给引擎，同时记在
``failures`` 里，执行器在引擎报 ``turn_failed`` 后据此把原错误交给调度器。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal, cast

import taifeng

from server.kernel.models.ports import ModelError, ModelRequest, UsagePurpose, refuse_secret_inputs

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.models.ports import ModelGateway, ModelResponse
    from server.kernel.scope import Label, Scope

__all__ = ["GatewayModelClient"]

Tier = Literal["fast", "balanced", "deep"]
_TIERS: frozenset[str] = frozenset({"fast", "balanced", "deep"})


class GatewayModelClient:
    """实现 ``taifeng.ModelClient``：每次采样都经 ``ModelGateway.complete``（用途 artisan）。"""

    def __init__(self, gateway: ModelGateway, scope: Scope, *, tier: str,
                 commission_id: str | None, input_labels: tuple[Label, ...]) -> None:
        """记下网关、匠人作用域、档位、委托号与输入标签。

        Raises:
            ValueError: 作用域的执行者不是匠人，或档位不是 fast/balanced/deep。
        """
        if scope.actor.kind != "artisan":
            raise ValueError("匠人的模型调用只能用匠人的作用域")
        if tier not in _TIERS:
            raise ValueError(f"不认识的模型档位：{tier!r}")
        self._gateway = gateway
        self._scope = scope
        self._tier = cast("Tier", tier)
        self._commission_id = commission_id
        self._labels = input_labels
        self.failures: list[ModelError] = []
        """网关抛过的模型错误，按先后记下。"""

    def session(self, *, cancel: taifeng.CancellationToken,
                model: str | None = None) -> _GatewaySession:
        """一轮采样的会话；``model`` 不用（档位由包清单定，网关把档位钉成真模型）。"""
        return _GatewaySession(self, cancel)

    def request_of(self, api_request: taifeng.ApiRequest) -> ModelRequest:
        """把引擎的 ``ApiRequest`` 换成网关的 ``ModelRequest``。"""
        messages: list[dict[str, Any]] = []
        if api_request.system_prompt:
            messages.append({"role": "system", "content": "\n\n".join(api_request.system_prompt)})
        messages.extend(m.model_dump(mode="json", exclude_none=True) for m in api_request.messages)
        tools = [{"name": t.name, "description": t.description, "input_schema": t.input_schema}
                 for t in api_request.tools]
        return ModelRequest(tier=self._tier, messages=messages, tools=tools,
                            max_output_tokens=api_request.max_output_tokens,
                            input_labels=self._labels)

    async def complete(self, api_request: taifeng.ApiRequest) -> ModelResponse:
        """经网关调一次；secret 标签在发请求之前就拒绝。模型错误记下后原样抛出。"""
        request = self.request_of(api_request)
        try:
            refuse_secret_inputs(request)
            return await self._gateway.complete(self._scope, request,
                                                purpose=UsagePurpose.ARTISAN,
                                                commission_id=self._commission_id)
        except ModelError as exc:
            self.failures.append(exc)
            raise


class _GatewaySession:
    """一轮采样：非流式调网关，再按序交出事件。"""

    def __init__(self, client: GatewayModelClient, cancel: taifeng.CancellationToken) -> None:
        """记下客户端与本轮的取消令牌。"""
        self._client = client
        self._cancel = cancel

    async def __aenter__(self) -> _GatewaySession:
        """没有要准备的连接。"""
        return self

    async def __aexit__(self, *exc: object) -> None:
        """没有要关的连接。"""

    def stream(self, request: taifeng.ApiRequest) -> AsyncIterator[taifeng.ResponseEvent]:
        """调一次网关，交出文字、工具调用与收尾事件。"""
        return self._events(request)

    async def _events(self, request: taifeng.ApiRequest) -> AsyncIterator[taifeng.ResponseEvent]:
        """事件生成器：被取消时抛 ``CancelledError``，不交半截回答。"""
        self._cancel.raise_if_cancelled()
        response = await self._client.complete(request)
        self._cancel.raise_if_cancelled()
        if response.text:
            yield taifeng.ResponseEvent(kind="text_delta", data={"text": response.text})
        for call in response.tool_calls:
            yield taifeng.ResponseEvent(kind="tool_call_done", data=_tool_call(call))
        usage = {"input_tokens": response.usage.input_tokens,
                 "output_tokens": response.usage.output_tokens}
        yield taifeng.ResponseEvent(kind="completed", data={
            "response_id": None, "usage": usage,
            "end_turn": not response.tool_calls})


def _tool_call(call: dict[str, Any]) -> dict[str, Any]:
    """网关的一条工具调用 → ``tool_call_done`` 的数据；参数不是字符串就转成 JSON。"""
    arguments = call["arguments"]
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False)
    return {"call_id": str(call["call_id"]), "name": str(call["name"]), "arguments": arguments}
