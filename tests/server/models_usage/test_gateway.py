"""模型网关测试：按主人密钥调用、记用量、过闸、搜索能力、出错与取消（验收 1、3、4、8–11）。"""

from __future__ import annotations

import functools
import logging
from datetime import timedelta
from decimal import Decimal
from typing import TYPE_CHECKING

import anyio
import pytest
import taifeng

from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.models.gateway import (
    PROBE_MAX_OUTPUT_TOKENS,
    ModelCallDenied,
    OwnerModelGateway,
    ProviderCallFailed,
)
from server.kernel.models.keys import KEY_NAME, PREV_KEY_NAME, key_digest
from server.kernel.models.ports import (
    BudgetExceeded,
    ModelKeyRejected,
    ModelNotConfigured,
    ModelProviderUnavailable,
    ModelRequest,
    UsagePurpose,
    WebSearchUnsupported,
)
from server.kernel.models.providers import BaseUrlRefused, provider_config
from server.kernel.scope import Actor
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.server.models_usage.conftest import PRESETS, build_gateway
from tests.server.models_usage.fake_provider import FakeEgress, FakeTurn

if TYPE_CHECKING:
    from server.kernel.gate.ports import GateDecision, GateRequest
    from server.kernel.models.keys import ProviderSettings
    from server.kernel.models.ports import UsageBudget
    from server.kernel.models.usage import UsageLedger
    from server.kernel.scope import Scope
    from server.kernel.storage.memory import MemoryStorage
    from tests.fakes.scheduler import FakeClock
    from tests.fakes.secrets import MemorySecretVault

A = scope_for("own_a")
B = scope_for("own_b")
KEY_A = "sk-aaaa-secretkey-1111"
KEY_B = "sk-bbbb-secretkey-2222"
ASK = ModelRequest(tier="fast", messages=[{"role": "user", "content": "你好"}])
OPENAI = provider_config("openai", base_url=None, models=None, presets=PRESETS)


def _compatible(model: str = "qwen-search") -> object:
    """兼容接口配置（云上主机）。"""
    return provider_config("openai_compatible", base_url="https://llm.example/v1",
                           models={"balanced": model}, presets=PRESETS)


class DenyGate(TableGate):
    """总是拒绝的闸门。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """先照常留痕，再改成拒绝。"""
        decision = await super().decide(request)
        self.decisions[decision.decision_id].verdict = "deny"
        return type(decision)("deny", "测试闸门总是拒绝", decision.decision_id)


_gateway = build_gateway


async def _calls(storage: MemoryStorage, scope: Scope = A) -> list[dict[str, object]]:
    """``usage.ModelCalled`` 事件的 payload。"""
    return [e.payload for e in await storage.read(scope, types=["usage.ModelCalled"])]


def _model_decisions(gate: TableGate) -> list[object]:
    """调模型的判定留痕。"""
    return [d for d in gate.decisions.values() if d.request.effect == EffectClass.MODEL_CALL]


async def test_unconfigured(gateway: OwnerModelGateway, egress: FakeEgress) -> None:
    """验收 1：没配密钥时 complete 抛 ModelNotConfigured，provider() 不抛。"""
    with pytest.raises(ModelNotConfigured):
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert (await gateway.provider(A)).configured is False
    assert egress.calls == []


async def test_each_owner_uses_own_key(gateway: OwnerModelGateway, settings: ProviderSettings,
                                       egress: FakeEgress) -> None:
    """验收 3：A、B 各用各的密钥。"""
    await settings.save(A, OPENAI, KEY_A)
    await settings.save(B, OPENAI, KEY_B)
    await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    await gateway.complete(B, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert [c.api_key for c in egress.calls] == [KEY_A, KEY_B]


async def test_complete_records_one_model_called(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage) -> None:
    """验收 4：一次 complete 恰好一条 usage.ModelCalled，数字与假服务一致，委托号在信封上。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(text="你好呀", input_tokens=10, output_tokens=5)]
    response = await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK,
                                      commission_id="com_1")
    events = await storage.read(A, types=["usage.ModelCalled"])
    assert len(events) == 1
    payload = events[0].payload
    assert payload["purpose"] == "owner_task" and payload["tier"] == "fast"
    assert payload["provider"] == "openai" and payload["model"] == OPENAI.models["fast"]
    assert payload["input_tokens"] == 10 and payload["output_tokens"] == 5
    assert payload["outcome"] == "ok" and payload["estimated"] is False
    assert payload["commission_id"] == "com_1" and events[0].commission_id == "com_1"
    assert response.text == "你好呀"
    assert response.usage.input_tokens == 10 and response.usage.output_tokens == 5
    assert response.usage.cost_estimate == Decimal(payload["cost_estimate"])  # type: ignore[arg-type]
    assert egress.calls[0].model == OPENAI.models["fast"]
    assert egress.calls[0].request.messages[0].content == "你好"


async def test_gate_decide_and_record_once(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        gate: TableGate, ledger: UsageLedger, budget: UsageBudget) -> None:
    """验收 11：一次 MODEL_CALL 判定、一次 record(done)；拒绝时不调供应商。"""
    await settings.save(A, OPENAI, KEY_A)
    await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    decisions = _model_decisions(gate)
    assert len(decisions) == 1
    record = decisions[0]
    assert record.outcome == "done"  # type: ignore[attr-defined]
    request = record.request  # type: ignore[attr-defined]
    assert request.action == "models.complete" and request.target == "self"
    assert request.origin == Origin.OWNER_SAID and request.change == "none"
    assert request.purpose == UsagePurpose.OWNER_TASK and request.summary == "调用模型（fast）"

    denied = _gateway(settings, ledger, budget, DenyGate(budget), egress)
    egress.calls.clear()
    with pytest.raises(ModelCallDenied) as caught:
        await denied.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert caught.value.status == 403 and caught.value.code == "model_call_denied"
    assert egress.calls == []


async def test_butler_origin(gateway: OwnerModelGateway, settings: ProviderSettings,
                             gate: TableGate) -> None:
    """不是主人本人调的：来源记为管家拟的。"""
    await settings.save(A, OPENAI, KEY_A)
    butler = A.as_actor(Actor("butler", "butler"))
    await gateway.complete(butler, ASK, purpose=UsagePurpose.PROACTIVE)
    assert _model_decisions(gate)[0].request.origin == Origin.BUTLER_DRAFTED  # type: ignore[attr-defined]


async def test_web_search_capability(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        ledger: UsageLedger, storage: MemoryStorage) -> None:
    """验收 8：兼容接口不支持搜索（模型名带 search 也不行）；OpenAI 的来源进 citations。"""
    await settings.save(B, _compatible("qwen-search"), KEY_B)  # type: ignore[arg-type]
    assert (await gateway.provider(B)).supports_web_search is False
    search = ModelRequest(tier="fast", messages=[{"role": "user", "content": "查"}],
                          web_search=True)
    with pytest.raises(WebSearchUnsupported):
        await gateway.complete(B, search, purpose=UsagePurpose.OWNER_TASK)
    assert egress.calls == []

    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(citations=("https://a.example",), search_calls=1)]
    response = await gateway.complete(A, search, purpose=UsagePurpose.OWNER_TASK)
    assert response.citations == ["https://a.example"]
    assert egress.calls[0].request.web_search is not None
    assert (await ledger.month(A))["search"]["calls"] == 1
    assert (await _calls(storage))[0]["search_calls"] == 1


async def test_tool_calls_folded(gateway: OwnerModelGateway, settings: ProviderSettings,
                                 egress: FakeEgress) -> None:
    """工具描述原样进请求。"""
    await settings.save(A, OPENAI, KEY_A)
    tool = {"name": "lookup", "description": "查", "input_schema": {"type": "object"}}
    request = ModelRequest(tier="balanced", messages=[{"role": "user", "content": "x"}],
                           tools=[tool], max_output_tokens=7)
    await gateway.complete(A, request, purpose=UsagePurpose.OWNER_TASK)
    sent = egress.calls[0].request
    assert sent.tools[0].name == "lookup" and sent.max_output_tokens == 7
    assert sent.web_search is None


async def test_key_rejected_marks_and_emits(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage) -> None:
    """服务商回 401：标记密钥失效、发 KeyRejected；之后 complete 抛 ModelNotConfigured。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(error="auth")]
    with pytest.raises(ModelKeyRejected):
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert len(await storage.read(A, types=["models.KeyRejected"])) == 1
    with pytest.raises(ModelNotConfigured, match="拒绝"):
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert len(egress.calls) == 1


async def test_rate_limit_retried_once(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage, gate: TableGate) -> None:
    """限流重试一次成功（记 ok）；连续两次 5xx 抛 ModelProviderUnavailable 并记一条估算的失败用量。

    假出口照 taifeng 真客户端的顺序：请求前先吐 created、server_model，非 200 先吐 error 再抛。
    """
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(error="rate_limit"), FakeTurn()]
    response = await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert len(egress.calls) == 2 and response.text == "好"
    assert (await _calls(storage))[0]["outcome"] == "ok"

    egress.calls.clear()
    egress.script = [FakeTurn(error="server"), FakeTurn(error="server")]
    with pytest.raises(ModelProviderUnavailable) as caught:
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert caught.value.__cause__ is not None
    assert len(egress.calls) == 2
    calls = await _calls(storage)
    assert len(calls) == 2
    assert calls[1]["outcome"] == "failed" and calls[1]["estimated"] is True
    assert calls[1]["input_tokens"] > 0 and calls[1]["output_tokens"] == 0  # type: ignore[operator]
    assert [d.outcome for d in _model_decisions(gate)] == ["done", "failed"]  # type: ignore[attr-defined]


async def test_cancel_mid_stream_records_cancelled(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage, gate: TableGate) -> None:
    """验收 10：中途取消，1 秒内停止读取，仍记一条 cancelled 的用量，闸门记 failed。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(hang_after_first=True)]
    with anyio.fail_after(1):
        async with anyio.create_task_group() as tg:
            tg.start_soon(functools.partial(gateway.complete, A, ASK,
                                            purpose=UsagePurpose.OWNER_TASK))
            await anyio.sleep(0.05)
            tg.cancel_scope.cancel()
    reads = egress.reads
    await anyio.sleep(0.05)
    assert egress.reads == reads == 1
    calls = await _calls(storage)
    assert len(calls) == 1 and calls[0]["outcome"] == "cancelled"
    assert calls[0]["estimated"] is True
    assert egress.calls[0].cancel.is_cancelled
    assert [d.outcome for d in _model_decisions(gate)] == ["failed"]  # type: ignore[attr-defined]


async def test_metered_stream_closed_early_is_cancelled(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage, gate: TableGate) -> None:
    """读到内容就关流：只取消供应商的子令牌（调用方令牌不动），记 cancelled，闸门记 failed。"""
    await settings.save(A, OPENAI, KEY_A)
    token = taifeng.CancellationToken()
    api_request = taifeng.ApiRequest.model_validate(
        {"model": "fast", "messages": [{"role": "user", "content": "x"}]})
    stream = gateway.metered_stream(A, api_request, tier="fast",
                                    purpose=UsagePurpose.OWNER_TASK, commission_id=None,
                                    labels=(), cancel=token)
    kinds = [(await anext(stream)).kind for _ in range(3)]
    assert kinds == ["created", "server_model", "text_delta"]
    await stream.aclose()  # type: ignore[attr-defined]
    # 只取消交给供应商的子令牌；调用方（taifeng 引擎这一轮）的令牌不受影响
    provider_token = egress.calls[0].cancel
    assert provider_token is not token and provider_token.is_cancelled
    assert not token.is_cancelled
    calls = await _calls(storage)
    assert len(calls) == 1 and calls[0]["outcome"] == "cancelled"
    assert [d.outcome for d in _model_decisions(gate)] == ["failed"]  # type: ignore[attr-defined]


async def test_stream_without_completed_is_failure(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage, gate: TableGate) -> None:
    """流没收到 ``completed`` 就结束：记 failed（估算用量），complete 抛错，不交出半截回答。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(text="半截", complete=False)]
    with pytest.raises(ModelProviderUnavailable):
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    calls = await _calls(storage)
    assert len(calls) == 1
    assert calls[0]["outcome"] == "failed" and calls[0]["estimated"] is True
    assert [d.outcome for d in _model_decisions(gate)] == ["failed"]  # type: ignore[attr-defined]


async def test_ledger_failure_does_not_mask_call_error(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        ledger: UsageLedger, gate: TableGate, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture) -> None:
    """调用已失败时记账又失败：抛原来的错并记错误日志；正常结束时记账失败照常抛出。闸门都留痕。"""
    await settings.save(A, OPENAI, KEY_A)

    async def broken(*_args: object, **_kwargs: object) -> None:
        """记账失败。"""
        raise RuntimeError("ledger down")

    monkeypatch.setattr(ledger, "record_call", broken)
    egress.script = [FakeTurn(error="server"), FakeTurn(error="server")]
    with pytest.raises(ModelProviderUnavailable):
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert any(r.levelno == logging.ERROR and "记账失败" in r.getMessage()
               for r in caplog.records)
    with pytest.raises(RuntimeError, match="ledger down"):
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert [d.outcome for d in _model_decisions(gate)] == ["failed", "done"]  # type: ignore[attr-defined]


async def test_base_url_checked_each_call(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        gate: TableGate, storage: MemoryStorage) -> None:
    """验收 9（调用侧）：主机此刻解析到私有地址，云上配置拒绝，不连供应商。"""
    await settings.save(A, _compatible("qwen"), KEY_A)  # type: ignore[arg-type]
    egress.hosts["llm.example"] = ["10.0.0.1"]
    with pytest.raises(BaseUrlRefused):
        await gateway.complete(A, ModelRequest(tier="balanced", messages=[]),
                               purpose=UsagePurpose.OWNER_TASK)
    assert egress.calls == []
    assert [d.outcome for d in _model_decisions(gate)] == ["failed"]  # type: ignore[attr-defined]
    assert await _calls(storage) == []


async def test_local_model_costs_nothing(
        settings: ProviderSettings, ledger: UsageLedger, budget: UsageBudget,
        gate: TableGate, egress: FakeEgress, storage: MemoryStorage) -> None:
    """自托管的本机模型：不填密钥也能调，花费记 0。"""
    gateway = OwnerModelGateway(settings=settings, ledger=ledger, budget=budget, gate=gate,
                                egress=egress, presets=PRESETS, allow_private_base_url=True,
                                retry_delay_seconds=0)
    local = provider_config("openai_compatible", base_url="http://127.0.0.1:11434/v1",
                            models={"balanced": "llama3"}, presets=PRESETS)
    await settings.save(A, local, None)
    response = await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert egress.calls[0].api_key == "" and response.usage.cost_estimate == Decimal(0)
    assert (await _calls(storage))[0]["cost_estimate"] == "0"


async def test_unpriced_model(gateway: OwnerModelGateway, settings: ProviderSettings,
                              storage: MemoryStorage) -> None:
    """价格表里没有的模型：账本记 null，响应里是 0。"""
    await settings.save(A, _compatible("qwen"), KEY_A)  # type: ignore[arg-type]
    response = await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    payload = (await _calls(storage))[0]
    assert payload["cost_estimate"] is None and payload["priced"] is False
    assert response.usage.cost_estimate == Decimal(0)


async def test_near_cap_owner_task_still_served(
        settings: ProviderSettings, ledger: UsageLedger, egress: FakeEgress) -> None:
    """快到上限：主动工作抛 BudgetExceeded 且不调供应商；主人交代的事照常。"""
    budget = FakeBudget("near_cap")
    gateway = _gateway(settings, ledger, budget, TableGate(budget), egress)
    await settings.save(A, OPENAI, KEY_A)
    with pytest.raises(BudgetExceeded) as caught:
        await gateway.complete(A, ASK, purpose=UsagePurpose.PROACTIVE)
    assert caught.value.state == "near_cap" and egress.calls == []
    await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert len(egress.calls) == 1


async def test_verify_uses_given_key(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage, gate: TableGate) -> None:
    """验证：用这把密钥在 fast 档发一次 16 token 的探测，过闸、记 owner_task 用量；401 不标记。"""
    await gateway.verify(A, OPENAI, KEY_A)
    call = egress.calls[0]
    assert call.api_key == KEY_A and call.model == OPENAI.models["fast"]
    assert call.request.max_output_tokens == PROBE_MAX_OUTPUT_TOKENS == 16
    payload = (await _calls(storage))[0]
    assert payload["purpose"] == "owner_task" and payload["tier"] == "fast"
    assert [d.outcome for d in _model_decisions(gate)] == ["done"]  # type: ignore[attr-defined]

    egress.script = [FakeTurn(error="auth")]
    with pytest.raises(ModelKeyRejected):
        await gateway.verify(A, OPENAI, KEY_B)
    assert await storage.read(A, types=["models.KeyRejected"]) == []
    assert await settings.current(A) is None


async def test_metered_stream_unknown_tier(gateway: OwnerModelGateway,
                                           settings: ProviderSettings) -> None:
    """``metered_stream`` 遇到未知档位抛 ``ValueError``。"""
    await settings.save(A, OPENAI, KEY_A)
    stream = gateway.metered_stream(
        A, taifeng.ApiRequest(model="huge"), tier="huge", purpose=UsagePurpose.OWNER_TASK,
        commission_id=None, labels=(), cancel=taifeng.CancellationToken())
    with pytest.raises(ValueError, match="档位"):
        await anext(aiter(stream))


async def test_key_never_leaks_in_logs(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        caplog: pytest.LogCaptureFixture) -> None:
    """一次成功、一次 401 之后，日志全文里没有密钥原文。"""
    caplog.set_level(logging.DEBUG)
    await settings.save(A, OPENAI, KEY_A)
    await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    egress.script = [FakeTurn(error="auth")]
    with pytest.raises(ModelKeyRejected) as caught:
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert KEY_A not in caplog.text and KEY_A not in str(caught.value)
    assert caplog.records, "失败时应当留下日志"


def _api(tier: str = "fast") -> taifeng.ApiRequest:
    """给 ``metered_stream`` 的最小请求。"""
    return taifeng.ApiRequest.model_validate(
        {"model": tier, "messages": [{"role": "user", "content": "x"}]})


async def _stream_kinds(gateway: OwnerModelGateway,
                        token: taifeng.CancellationToken) -> list[str]:
    """跑一次 ``metered_stream``，收下全部事件的种类。"""
    stream = gateway.metered_stream(A, _api(), tier="fast", purpose=UsagePurpose.OWNER_TASK,
                                    commission_id=None, labels=(), cancel=token)
    return [event.kind async for event in stream]


async def test_retry_drops_failed_attempt_preamble(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage) -> None:
    """限流后重试成功：第一次尝试的 created/server_model/error 不交出去，只交成功那次的事件。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(error="rate_limit"), FakeTurn()]
    kinds = await _stream_kinds(gateway, taifeng.CancellationToken())
    assert kinds == ["created", "server_model", "text_delta", "completed"]
    assert len(egress.calls) == 2
    calls = await _calls(storage)
    assert len(calls) == 1 and calls[0]["outcome"] == "ok" and calls[0]["estimated"] is False


async def test_failure_without_retry_forwards_preamble(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress) -> None:
    """不重试的失败（401）：前导事件照样交出，再抛网关错误。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(error="auth")]
    seen: list[str] = []
    stream = gateway.metered_stream(A, _api(), tier="fast", purpose=UsagePurpose.OWNER_TASK,
                                    commission_id=None, labels=(),
                                    cancel=taifeng.CancellationToken())
    with pytest.raises(ModelKeyRejected):
        async for event in stream:
            seen.append(event.kind)
    assert seen == ["created", "server_model", "error"]
    assert len(egress.calls) == 1


async def test_mid_stream_failure_not_retried(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage) -> None:
    """已经交出内容后才 5xx：不重试，记 failed。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(error="server", error_after_text=True), FakeTurn()]
    with pytest.raises(ProviderCallFailed) as caught:
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert caught.value.failure_class == "provider_internal" and caught.value.accepted
    assert len(egress.calls) == 1
    assert (await _calls(storage))[0]["outcome"] == "failed"


async def test_caller_cancel_propagates_to_provider_token(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress) -> None:
    """调用方取消自己的令牌：交给供应商的子令牌跟着取消，流停下来。"""
    await settings.save(A, OPENAI, KEY_A)
    egress.script = [FakeTurn(hang_after_first=True)]
    token = taifeng.CancellationToken()
    with anyio.fail_after(1):
        async with anyio.create_task_group() as tg:
            tg.start_soon(_stream_kinds, gateway, token)
            while not egress.calls:  # noqa: ASYNC110 —— 轮询带 1 秒期限
                await anyio.sleep(0.01)
            token.cancel()
    assert egress.calls[0].cancel is not token and egress.calls[0].cancel.is_cancelled


@pytest.mark.parametrize("script", [
    [FakeTurn(error="context_window")],
    [FakeTurn(error="server", accepted=True), FakeTurn(error="server", accepted=True)],
    [FakeTurn(text="半截", complete=False)],
])
async def test_verify_truncated_or_accepted_probe_passes(
        gateway: OwnerModelGateway, egress: FakeEgress, storage: MemoryStorage,
        script: list[FakeTurn]) -> None:
    """探测被截断（response.incomplete）、受理后才出错、没正常收尾：密钥已过鉴权，算通过。"""
    egress.script = list(script)
    await gateway.verify(A, OPENAI, KEY_A)
    assert len(egress.calls) == len(script)
    assert (await _calls(storage))[0]["purpose"] == "owner_task"


@pytest.mark.parametrize(("errors", "failure"), [
    (["invalid_request"], "invalid_request"),
    (["rate_limit", "rate_limit"], "provider_rate_limit"),
    (["server", "server"], "provider_internal"),
    (["transport", "transport"], "provider_transport"),
])
async def test_verify_unavailable_or_bad_request(
        gateway: OwnerModelGateway, egress: FakeEgress, errors: list[str],
        failure: str) -> None:
    """受理之前就失败：请求填错是 invalid_request，限流、服务商内部、传输是暂时不可用。"""
    egress.script = [FakeTurn(error=e) for e in errors]
    with pytest.raises(ProviderCallFailed) as caught:
        await gateway.verify(A, OPENAI, KEY_A)
    assert caught.value.failure_class == failure and not caught.value.accepted
    assert len(egress.calls) == len(errors)


async def test_key_swap_in_progress_fails_closed(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage, gate: TableGate) -> None:
    """文档已换成新地址与新密钥指纹、保管库里还是旧密钥：拒绝调用，旧密钥不发往新主机。"""
    await settings.save(A, OPENAI, KEY_A)
    doc = await storage.documents.get(A, "models.provider", "current")
    assert doc is not None and doc.body["key_digest"] == key_digest(KEY_A)
    swapped = {**doc.body, "kind": "openai_compatible", "base_url": "https://llm.example/v1",
               "base_url_host": "llm.example", "key_digest": key_digest(KEY_B)}
    async with storage.unit_of_work(A) as uow:
        await uow.documents.put(A, "models.provider", "current", swapped, label=doc.label,
                                expected_version=doc.version)
    with pytest.raises(ModelProviderUnavailable, match="正在更换"):
        await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert egress.calls == []
    assert await _calls(storage) == []
    assert [d.outcome for d in _model_decisions(gate)] == ["failed"]  # type: ignore[attr-defined]


async def test_call_purges_expired_previous_key(
        gateway: OwnerModelGateway, settings: ProviderSettings, vault: MemorySecretVault,
        storage: MemoryStorage, clock: FakeClock) -> None:
    """撤回窗口过后，一次模型调用（不经 provider()）就清掉上一把密钥与上一份配置。"""
    await settings.save(A, OPENAI, KEY_A)
    await settings.save(A, OPENAI, KEY_B)
    await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert PREV_KEY_NAME in await vault.names(A.owner_id)
    await clock.advance(timedelta(days=30, seconds=1).total_seconds())
    await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    assert await vault.names(A.owner_id) == [KEY_NAME]
    assert await storage.documents.get(A, "models.provider_prev", "previous") is None
