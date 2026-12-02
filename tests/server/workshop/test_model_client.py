"""匠人的模型适配器：每次调用经网关、用途 artisan、带委托号；工具调用变事件；secret 先拒。"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import pytest
import taifeng

from server.contexts.workshop.adapters.model_client import GatewayModelClient
from server.kernel.models.ports import (
    ModelResponse,
    SecretInputRefused,
    Usage,
    UsagePurpose,
)
from server.kernel.scope import OWNER_LABEL, Actor, Compartment, Label
from tests.fakes.models import ScriptedModel, reply
from tests.fakes.scope import scope_for

ARTISAN = scope_for("own_a", Actor("artisan", "document"))
SECRET = Label(Compartment.private(), "owner", "secret")


def _api(text: str = "写一份方案") -> taifeng.ApiRequest:
    """引擎会发的请求：一段系统提示、一条用户消息、一个工具。"""
    return taifeng.ApiRequest.model_validate({
        "model": "balanced",
        "system_prompt": ["你是文档匠人。"],
        "messages": [{"role": "user", "content": text}],
        "tools": [{"name": "file_write", "description": "写文件",
                   "input_schema": {"type": "object"}}],
    })


async def _drain(client: GatewayModelClient,
                 request: taifeng.ApiRequest) -> list[taifeng.ResponseEvent]:
    """跑一轮采样，收下全部事件。"""
    token = taifeng.CancellationToken(name="test")
    async with client.session(cancel=token) as session:
        return [event async for event in session.stream(request)]


def _client(model: ScriptedModel, labels: tuple[Label, ...] = (OWNER_LABEL,)) -> GatewayModelClient:
    """接到脚本模型上的适配器。"""
    return GatewayModelClient(model, ARTISAN, tier="balanced", commission_id="com_1",
                              input_labels=labels)


async def test_every_call_goes_through_gateway_as_artisan() -> None:
    """两次采样都经网关：用途 artisan、委托号、匠人作用域、档位、系统消息在第一条。"""
    model = ScriptedModel([reply("好的"), reply("交了")])
    client = _client(model)
    first = await _drain(client, _api())
    await _drain(client, _api("再来"))
    assert [c.purpose for c in model.calls] == [UsagePurpose.ARTISAN] * 2
    assert {c.commission_id for c in model.calls} == {"com_1"}
    request = model.calls[0].request
    assert request.tier == "balanced"
    assert request.input_labels == (OWNER_LABEL,)
    assert request.messages[0] == {"role": "system", "content": "你是文档匠人。"}
    assert request.messages[1]["role"] == "user"
    assert request.tools == [{"name": "file_write", "description": "写文件",
                              "input_schema": {"type": "object"}}]
    assert [e.kind for e in first] == ["text_delta", "completed"]
    assert first[0].data == {"text": "好的"}
    assert first[-1].data["usage"] == {"input_tokens": 10, "output_tokens": 5}


async def test_tool_calls_become_events() -> None:
    """每个工具调用一条 tool_call_done，按序，最后 completed。"""
    response = ModelResponse(
        text="先写文件", citations=[], usage=Usage(3, 4, Decimal(0)),
        tool_calls=[{"call_id": "c1", "name": "file_write", "arguments": '{"path": "a"}'},
                    {"call_id": "c2", "name": "run_script", "arguments": {"x": 1}}])
    events = await _drain(_client(ScriptedModel([response])), _api())
    assert [e.kind for e in events] == ["text_delta", "tool_call_done", "tool_call_done",
                                        "completed"]
    assert events[1].data == {"call_id": "c1", "name": "file_write", "arguments": '{"path": "a"}'}
    assert json.loads(events[2].data["arguments"]) == {"x": 1}
    assert events[-1].data["usage"] == {"input_tokens": 3, "output_tokens": 4}
    assert events[-1].data["end_turn"] is False


async def test_secret_label_refused() -> None:
    """输入里有 secret：抛 SecretInputRefused，一次模型调用都没有，错误记在 failures。"""
    model = ScriptedModel([reply("不该到这")])
    client = _client(model, labels=(OWNER_LABEL, SECRET))
    with pytest.raises(SecretInputRefused):
        await _drain(client, _api())
    assert model.calls == []
    assert len(client.failures) == 1


def test_owner_scope_rejected() -> None:
    """不能用主人本人的作用域调模型。"""
    with pytest.raises(ValueError, match="匠人"):
        GatewayModelClient(ScriptedModel(), scope_for("own_a"), tier="balanced",
                           commission_id=None, input_labels=())


async def test_cancelled_token_raises_without_call() -> None:
    """本轮已被取消：不调网关，抛 CancelledError。"""
    model = ScriptedModel([reply("x")])
    token = taifeng.CancellationToken(name="test")
    token.cancel()
    session = _client(model).session(cancel=token)
    with pytest.raises(asyncio.CancelledError):
        _ = [e async for e in session.stream(_api())]
    assert model.calls == []
