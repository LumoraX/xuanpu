"""模型网关一次调用用到的零件：错误、事件分类、计量与回答折叠、请求转换。

从 ``gateway`` 拆出来，只放不做 IO 的部分；``gateway`` 照旧导出两个错误类。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pydantic
import taifeng

from server.kernel.errors import InvalidRequestError
from server.kernel.models.ports import ModelError, ModelProviderUnavailable

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.models.ports import ModelRequest

PREAMBLE = frozenset({"created", "server_model", "rate_limits", "prompt_cache", "error"})
"""前导事件：不算「已经交出内容」，一次尝试出内容之前先留着。"""

BEFORE_ACCEPT = frozenset({"created", "server_model", "error"})
"""服务商受理请求（HTTP 200）之前也会出现的事件；见到别的事件说明请求已被受理、鉴权已过。"""


class ModelCallDenied(ModelError):  # noqa: N818 —— 与规范里其余错误同一套命名
    """闸门不放行这次模型调用（第 8 节契约变更请求 1）。"""

    code = "model_call_denied"
    status = 403


class ProviderCallFailed(ModelProviderUnavailable):
    """服务商这次调用没成（不是密钥被拒）：带 taifeng 的失败类别与请求是否已被受理。

    是 ``ModelProviderUnavailable`` 的子类，调用方照旧按「暂时不可用」处理；验证密钥时
    据 ``failure_class`` 与 ``accepted`` 区分「密钥是好的」「请求填错了」「服务商不可用」。
    """

    def __init__(self, message: str, *, failure_class: str, accepted: bool) -> None:
        """
        Args:
            message: 对主人说的一句话（不带密钥与地址）。
            failure_class: taifeng 的失败类别；流没正常收尾为 ``unfinished``。
            accepted: 出错前服务商是否已受理请求（鉴权已过）。
        """
        super().__init__(message)
        self.failure_class = failure_class
        self.accepted = accepted


@dataclass
class Meter:
    """一次调用中边收边记的计量。"""

    started: bool = False
    """已经连向供应商（要记用量）。"""
    emitted: bool = False
    """已经交出过内容事件（之后出错不再重试）。"""
    accepted: bool = False
    """这次尝试服务商已受理请求（见过 ``BEFORE_ACCEPT`` 以外的事件）。"""
    completed: bool = False
    usage: taifeng.TokenUsage | None = None
    errored: bool = False
    """这次尝试的流里报过错（每次尝试重置）。"""
    search_ids: set[str] = field(default_factory=set)

    def next_attempt(self) -> None:
        """开始新的一次尝试：清掉上一次尝试的错误与受理状态。"""
        self.errored = False
        self.accepted = False

    def observe(self, event: taifeng.ResponseEvent) -> None:
        """看一条事件：记内容与受理、``completed`` 的用量、完成了的搜索、流里的错误。"""
        if event.kind not in PREAMBLE:
            self.emitted = True
        if event.kind not in BEFORE_ACCEPT:
            self.accepted = True
        if event.kind == "completed":
            self.completed = True
            raw = event.data.get("usage")
            # 没带用量的 completed 按「没收到用量」处理，记账时标 estimated
            self.usage = None if raw is None else taifeng.TokenUsage.model_validate(raw)
        elif event.kind == "web_search_call" and event.data.get("status") == "completed":
            self.search_ids.add(str(event.data["call_id"]))
        elif event.kind == "error":
            self.errored = True


@dataclass
class Folded:
    """``complete`` 把事件流折叠成一条回答。"""

    text: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)

    def add(self, event: taifeng.ResponseEvent) -> None:
        """并入一条事件。"""
        data = event.data
        if event.kind == "text_delta":
            self.text.append(str(data["text"]))
        elif event.kind == "tool_call_done":
            self.tool_calls.append({"call_id": data["call_id"], "name": data["name"],
                                    "arguments": data["arguments"]})
        elif event.kind == "web_search_citations":
            for citation in data["citations"]:
                url = str(citation["url"])
                if url not in self.citations:
                    self.citations.append(url)


def _wire_tool_call(call: Mapping[str, Any]) -> dict[str, Any]:
    """一条工具调用换成 taifeng 认的线上形状 ``{"id", "type", "function": {"name", "arguments"}}``。

    ``ModelResponse.tool_calls`` 的形状是 ``{"call_id", "name", "arguments"}``，调用方会把它原样放回
    下一次请求的 assistant 消息；已是线上形状（带 ``function``）的照原样。参数是字典时转成 JSON 串。
    """
    if "function" in call:
        return dict(call)
    arguments = call.get("arguments")
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments if arguments is not None else {}, ensure_ascii=False)
    return {"id": call["call_id"], "type": "function",
            "function": {"name": call["name"], "arguments": arguments}}


def _wire_message(message: Mapping[str, Any]) -> dict[str, Any]:
    """一条消息：带工具调用的把每条调用换成线上形状（``_wire_tool_call``）。"""
    out = dict(message)
    calls = out.get("tool_calls")
    if calls:
        out["tool_calls"] = [_wire_tool_call(call) for call in calls]
    return out


def api_request_of(request: ModelRequest) -> taifeng.ApiRequest:
    """把 ``ModelRequest`` 换成 taifeng 请求；``model`` 先填档位名，由档位客户端钉成真模型。

    消息里的工具调用可以是网关自己交出的 ``ModelResponse.tool_calls`` 形状，在这里换成线上形状。
    """
    try:
        tools = [{key: tool[key] for key in ("name", "description", "input_schema")}
                 for tool in request.tools]
        return taifeng.ApiRequest.model_validate({
            "model": request.tier,
            "messages": [_wire_message(message) for message in request.messages],
            "tools": tools,
            "max_output_tokens": request.max_output_tokens,
            "web_search": taifeng.WebSearchConfig() if request.web_search else None,
        })
    except KeyError as exc:
        raise InvalidRequestError(f"工具描述缺字段：{exc.args[0]}") from exc
    except pydantic.ValidationError as exc:
        raise InvalidRequestError(f"模型请求格式不对：{exc.error_count()} 处错误") from exc


__all__ = ["BEFORE_ACCEPT", "PREAMBLE", "Folded", "Meter", "ModelCallDenied",
           "ProviderCallFailed", "api_request_of"]
