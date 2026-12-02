"""``api_request_of``：网关把 ``ModelRequest`` 换成 taifeng 请求（I1 端到端暴露的接线缺口）。

``ModelResponse.tool_calls`` 的形状是 ``{"call_id", "name", "arguments"}``；调用方（如管家的规划循环）把它
原样放回下一次请求的 assistant 消息。taifeng 的 ``ApiMessage.tool_calls`` 认的是供应商线上形状
``{"id", "type": "function", "function": {"name", "arguments"}}``，网关要负责换过去，不然第二轮就
因为「模型请求格式不对」整轮失败。
"""

from __future__ import annotations

from server.kernel.models.call_parts import api_request_of
from server.kernel.models.ports import ModelRequest


def _history(arguments: object) -> ModelRequest:
    """一轮规划的历史：主人的话、带工具调用的回答、工具结果。"""
    return ModelRequest(tier="balanced", messages=(
        {"role": "user", "content": "明早九点开会"},
        {"role": "assistant", "content": "",
         "tool_calls": [{"call_id": "c1", "name": "understand", "arguments": arguments}]},
        {"role": "tool", "content": "已领会。", "tool_call_id": "c1"}))


def test_response_shaped_tool_calls_are_replayed() -> None:
    """网关自己交出的工具调用形状放回请求里：换成函数调用项，名字、参数、call_id 都对得上。"""
    request = api_request_of(_history('{"literal": "x"}'))
    calls = [i for i in request.input_items if i.type == "function_call"]
    outputs = [i for i in request.input_items if i.type == "function_call_output"]
    assert [(c.call_id, c.name, c.arguments) for c in calls] == [
        ("c1", "understand", '{"literal": "x"}')]
    assert [o.call_id for o in outputs] == ["c1"]


def test_dict_arguments_become_json() -> None:
    """参数已是字典时转成 JSON 串（中文不转义）。"""
    request = api_request_of(_history({"literal": "开会"}))
    (call,) = [i for i in request.input_items if i.type == "function_call"]
    assert call.arguments == '{"literal": "开会"}'


def test_wire_shaped_tool_calls_untouched() -> None:
    """已是线上形状的照原样交给 taifeng。"""
    request = api_request_of(ModelRequest(tier="fast", messages=(
        {"role": "assistant", "content": "",
         "tool_calls": [{"id": "w1", "type": "function",
                         "function": {"name": "reply", "arguments": "{}"}}]},)))
    (call,) = [i for i in request.input_items if i.type == "function_call"]
    assert (call.call_id, call.name) == ("w1", "reply")
