"""密钥、档位与上限的命令与组合接线测试（验收 2、6、12、13）。"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, cast

import pytest

from server.composition import Composer, compose_all
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.export import DocumentExportable
from server.kernel.gate.ports import EffectClass, Gate, UndoRegistry
from server.kernel.models.keys import KEY_NAME, PREV_KEY_NAME, UsageExportable
from server.kernel.models.ports import (
    ModelGateway,
    ModelNotConfigured,
    ModelRequest,
    UsageBudget,
    UsageMeter,
    UsagePurpose,
)
from server.kernel.models.providers import ProviderEgress
from server.kernel.secrets import SecretVault
from server.kernel.storage.ports import OwnerInventory, Storage
from tests.fakes.export import ZipExportSink, read_package
from tests.fakes.scope import scope_for
from tests.fakes.secrets import MemorySecretVault
from tests.server.models_usage.fake_provider import FakeEgress, FakeTurn
from tests.server.test_v1_wiring import config

if TYPE_CHECKING:
    from server.kernel.events.ports import EventReader

A = scope_for("own_a")
MODULES = ["tests.server.models_usage.composition_fake_egress", "server.composition.usage",
           "tests.fakes.composition_filler"]
SECRET = "sk-proj-SECRETVALUE9876"  # noqa: S105
SECRET_B = "sk-proj-OTHERVALUEb222"  # noqa: S105
SECRET_C = "sk-proj-THIRDVALUEc333"  # noqa: S105


def build(**usage: Any) -> Composer:
    """组合：假出口、本线真组合模块、补齐的假实现。"""
    cfg = config()
    if usage:
        raw = cfg.model_dump(mode="json")
        raw["v1"]["usage"] = usage
        cfg = ServerConfig.model_validate(raw)
    composer = compose_all(cfg, modules=MODULES)
    composer.provide_platform(SecretVault, MemorySecretVault())  # 平台端口：应用启动时才交出
    return composer


@pytest.fixture
def composer() -> Composer:
    """默认配置的组合根。"""
    return build()


def _bus(composer: Composer) -> CommandBus:
    """命令总线。"""
    return cast("CommandBus", composer.port(CommandBus))


def _egress(composer: Composer) -> FakeEgress:
    """假出口。"""
    return cast("FakeEgress", composer.port(ProviderEgress))


async def _set_key(composer: Composer, key: str = SECRET, **extra: Any) -> Any:
    """设一把 OpenAI 密钥。"""
    return await _bus(composer).dispatch(A, "models.set_key",
                                         {"provider": "openai", "api_key": key, **extra})


async def test_set_key_verifies_then_stores(composer: Composer) -> None:
    """成功：假出口收到一次 16 token 的探测调用，key_hint 是末 4 位；服务商拒绝：什么都没存。"""
    result = await _set_key(composer)
    assert result.ok and result.undo is not None
    calls = _egress(composer).calls
    assert len(calls) == 1 and calls[0].request.max_output_tokens == 16
    assert result.data["key_hint"].endswith(SECRET[-4:])
    assert result.data["provider"] == "openai" and isinstance(result.data["models"], dict)

    other = build()
    _egress(other).script.append(FakeTurn(error="auth"))
    bad = await _set_key(other)
    assert not bad.ok and bad.data["error"] == "key_invalid"
    vault = cast("SecretVault", other.port(SecretVault))
    assert await vault.names(A.owner_id) == []
    assert await _bus(other).query(A, "models.provider", {}) == {
        "configured": False, "provider": None, "display_name": None, "models": {},
        "supports_web_search": False, "key_hint": None, "base_url_host": None}
    storage = cast("Storage", other.port(Storage))
    assert await storage.documents.get(A, "models.provider", "current") is None


async def test_set_key_provider_unavailable_and_base_url_refused(composer: Composer) -> None:
    """服务商出错 → provider_unavailable；地址不过出口检查 → base_url_refused；都不存。"""
    _egress(composer).script.extend([FakeTurn(error="server"), FakeTurn(error="server")])
    down = await _set_key(composer)
    assert not down.ok and down.data["error"] == "provider_unavailable"
    refused = await _bus(composer).dispatch(A, "models.set_key", {
        "provider": "openai_compatible", "api_key": SECRET, "base_url": "http://llm.example/v1",
        "balanced_model": "m"})
    assert not refused.ok and refused.data["error"] == "base_url_refused"
    vault = cast("SecretVault", composer.port(SecretVault))
    assert await vault.names(A.owner_id) == []


async def test_set_key_needs_key_unless_loopback() -> None:
    """没填密钥：云上的兼容接口不行（不调用、不存）；回环上的本地模型可以。"""
    composer = build(allow_private_base_url=True)
    refused = await _bus(composer).dispatch(A, "models.set_key", {
        "provider": "openai_compatible", "base_url": "https://llm.example/v1",
        "balanced_model": "m"})
    assert not refused.ok and refused.reason == "要填密钥"
    assert _egress(composer).calls == []
    local = await _bus(composer).dispatch(A, "models.set_key", {
        "provider": "openai_compatible", "base_url": "http://127.0.0.1:11434/v1",
        "balanced_model": "llama"})
    assert local.ok and local.data["key_hint"] is None


async def test_key_never_leaks(composer: Composer, caplog: pytest.LogCaptureFixture) -> None:
    """密钥原文不进文档、事件、表单、查询、导出包、闸门判定记录与日志。"""
    caplog.set_level(logging.DEBUG)
    bus = _bus(composer)
    assert (await _set_key(composer)).ok
    storage = cast("Storage", composer.port(Storage))
    inventory = cast("OwnerInventory", storage)
    exporter = DocumentExportable(storage, events=cast("EventReader", storage),
                                  inventory=inventory)
    sink = ZipExportSink(owner_id=A.owner_id, exported_at=datetime(2026, 12, 1, tzinfo=UTC))
    await exporter.export(A, sink)
    await UsageExportable(lambda: cast("SecretVault", composer.port(SecretVault))).export(A, sink)
    package = read_package(sink.finish())
    docs: list[Any] = []
    for collection in await inventory.collections(A):
        page = await storage.documents.query(A, collection, limit=500)
        docs.extend(d.body for d in page.items)
    events = await cast("EventReader", storage).read(A, after_seq=0, limit=500)
    gate = cast("Any", composer.port(Gate))
    haystacks = [
        *package.values(),
        json.dumps([f.as_json() for f in bus.forms("zh")]).encode(),
        json.dumps(await bus.query(A, "models.provider", {})).encode(),
        repr(gate.decisions).encode(),
        caplog.text.encode(),
        json.dumps(docs, default=str).encode(),
        repr(events).encode(),
    ]
    assert docs and events and "documents/models.provider.jsonl" in package
    for blob in haystacks:
        assert b"SECRETVALUE" not in blob


async def test_cap_undo_restores_previous(composer: Composer) -> None:
    """设上限 10、记 8 美元 → near_cap；改 20 → normal；撤回第二次 → 回到 10。"""
    bus = _bus(composer)
    budget = cast("UsageBudget", composer.port(UsageBudget))
    meter = cast("UsageMeter", composer.port(UsageMeter))
    first = await bus.dispatch(A, "usage.set_cap", {"amount": "10"})
    assert first.ok and first.undo is not None
    await meter.record_search(A, purpose=UsagePurpose.OWNER_TASK, provider="test",
                              cost_estimate=Decimal("8"))
    assert await budget.state(A) == "near_cap"
    assert not (await budget.admit(A, UsagePurpose.PROACTIVE)).allowed
    second = await bus.dispatch(A, "usage.set_cap", {"amount": "20"})
    assert second.ok and second.undo is not None
    assert await budget.state(A) == "normal"
    assert (await budget.admit(A, UsagePurpose.PROACTIVE)).allowed
    undo = cast("UndoRegistry", composer.port(UndoRegistry))
    assert (await undo.undo(A, second.undo.undo_id)).ok
    month = await bus.query(A, "usage.month", {})
    assert month["cap"]["amount"] == "10" and month["state"] == "near_cap"


async def test_cap_validation(composer: Composer) -> None:
    """金额不为正、提醒比例越界：拒绝而不是抛。"""
    bus = _bus(composer)
    assert not (await bus.dispatch(A, "usage.set_cap", {"amount": "0"})).ok
    assert not (await bus.dispatch(A, "usage.set_cap",
                                   {"amount": "5", "near_ratio": "1.5"})).ok


async def test_set_key_undo_and_stale_undo_refused(composer: Composer) -> None:
    """设 A、B 后撤回 B 回到 A；再设 C，用更早的令牌撤回被拒，当前仍是 C。"""
    undo = cast("UndoRegistry", composer.port(UndoRegistry))
    vault = cast("SecretVault", composer.port(SecretVault))
    bus = _bus(composer)
    assert (await _set_key(composer, SECRET)).ok
    second = await _set_key(composer, SECRET_B)
    assert await vault.get(A.owner_id, KEY_NAME) == SECRET_B
    assert second.undo is not None and (await undo.undo(A, second.undo.undo_id)).ok
    assert await vault.get(A.owner_id, KEY_NAME) == SECRET

    third = await _set_key(composer, SECRET_B)
    assert third.ok and third.undo is not None
    fourth = await _set_key(composer, SECRET_C)
    assert fourth.ok
    stale_token = cast("Any", undo).entries[third.undo.undo_id].inverse["token"]
    stale = await bus.dispatch(A, "models.restore_key", {"token": stale_token})
    assert not stale.ok
    assert await vault.get(A.owner_id, KEY_NAME) == SECRET_C


async def test_tier_models_undo(composer: Composer) -> None:
    """改档位模型；撤回带旧值；没配时拒绝。"""
    bus = _bus(composer)
    assert not (await bus.dispatch(A, "models.set_tier_models", {"fast_model": "x"})).ok
    assert (await _set_key(composer)).ok
    old = (await bus.query(A, "models.provider", {}))["models"]
    changed = await bus.dispatch(A, "models.set_tier_models", {"fast_model": "tiny"})
    assert changed.ok and changed.data["models"]["fast"] == "tiny"
    assert not (await bus.dispatch(A, "models.set_tier_models", {})).ok
    undo = cast("UndoRegistry", composer.port(UndoRegistry))
    assert changed.undo is not None and (await undo.undo(A, changed.undo.undo_id)).ok
    assert (await bus.query(A, "models.provider", {}))["models"] == old


async def test_remove_key(composer: Composer) -> None:
    """删密钥：两把密钥都没了，网关报没配。"""
    vault = cast("SecretVault", composer.port(SecretVault))
    assert (await _set_key(composer, SECRET)).ok and (await _set_key(composer, SECRET_B)).ok
    assert {KEY_NAME, PREV_KEY_NAME} <= set(await vault.names(A.owner_id))
    assert (await _bus(composer).dispatch(A, "models.remove_key", {})).ok
    assert await vault.names(A.owner_id) == []
    gateway = cast("ModelGateway", composer.port(ModelGateway))
    with pytest.raises(ModelNotConfigured):
        await gateway.complete(A, ModelRequest(tier="fast", messages=[{"role": "user",
                                                                       "content": "hi"}]),
                               purpose=UsagePurpose.OWNER_TASK)


def test_every_command_has_form_and_effect(composer: Composer) -> None:
    """五条命令中英表单齐全，api_key 是 secret，效应都是主人自己的地盘，remove_key 不可撤回。"""
    names = {"models.set_key", "models.restore_key", "models.set_tier_models",
             "models.remove_key", "usage.set_cap"}
    bus = _bus(composer)
    for locale in ("zh", "en"):
        forms = {f.command: f for f in bus.forms(locale)}
        assert names <= set(forms)
        assert all(forms[n].section == "settings" for n in names)
    key_field = next(f for f in {f.command: f for f in bus.forms("zh")}["models.set_key"].fields
                     if f.name == "api_key")
    assert key_field.kind == "secret"
    specs = composer.commands()
    assert all(specs[n].effect is EffectClass.OWNER_DOMAIN for n in names)
    assert specs["models.remove_key"].undoable is False


async def test_usd_cap_refused_when_unpriced(composer: Composer) -> None:
    """兼容接口的模型没价格：按美元设上限被拒，按 token 可以。"""
    bus = _bus(composer)
    assert (await bus.dispatch(A, "models.set_key", {
        "provider": "openai_compatible", "api_key": SECRET, "base_url": "https://llm.example/v1",
        "balanced_model": "mystery"})).ok
    refused = await bus.dispatch(A, "usage.set_cap", {"amount": "5", "unit": "usd"})
    assert not refused.ok and "没有价格" in (refused.reason or "")
    assert (await bus.dispatch(A, "usage.set_cap", {"amount": "5000", "unit": "tokens"})).ok


def deny_model_calls(composer: Composer, monkeypatch: pytest.MonkeyPatch) -> None:
    """让组合根里的闸门拒绝一切调模型（照常留痕，再改成拒绝）。"""
    gate = cast("Any", composer.port(Gate))
    real = gate.decide

    async def decide(request: Any) -> Any:
        """调模型的判定改成拒绝。"""
        decision = await real(request)
        if request.effect is not EffectClass.MODEL_CALL:
            return decision
        gate.decisions[decision.decision_id].verdict = "deny"
        return type(decision)("deny", "测试闸门拒绝调模型", decision.decision_id)

    monkeypatch.setattr(gate, "decide", decide)


async def test_set_key_call_denied(composer: Composer, monkeypatch: pytest.MonkeyPatch) -> None:
    """闸门不放行验证调用：call_denied，不调供应商、什么都不存。"""
    deny_model_calls(composer, monkeypatch)
    denied = await _set_key(composer)
    assert not denied.ok and denied.data["error"] == "call_denied"
    assert _egress(composer).calls == []
    assert await cast("SecretVault", composer.port(SecretVault)).names(A.owner_id) == []


async def test_set_key_invalid_request_is_invalid_config(composer: Composer) -> None:
    """服务商不接受请求（如模型名不存在，404/400）：invalid_config，不存。"""
    _egress(composer).script.append(FakeTurn(error="invalid_request"))
    bad = await _set_key(composer, fast_model="no-such-model")
    assert not bad.ok and bad.data["error"] == "invalid_config"
    assert bad.reason == "服务商不接受这次请求，请检查模型名与接口地址"
    assert await cast("SecretVault", composer.port(SecretVault)).names(A.owner_id) == []


async def test_set_key_truncated_probe_is_verified(composer: Composer) -> None:
    """探测被输出上限截断（推理模型常见）：密钥已过鉴权，照样存下。"""
    _egress(composer).script.append(FakeTurn(error="context_window"))
    assert (await _set_key(composer)).ok


async def _usd_cap(composer: Composer, amount: str = "10") -> None:
    """设一个按美元的月上限。"""
    assert (await _bus(composer).dispatch(A, "usage.set_cap", {"amount": amount})).ok


async def test_usd_cap_refuses_switch_to_unpriced_model(composer: Composer) -> None:
    """有按美元的上限时：换成没价格的模型（set_key、set_tier_models）被拒，不先发验证调用。"""
    bus = _bus(composer)
    await _usd_cap(composer)
    assert (await _set_key(composer)).ok
    unpriced = await bus.dispatch(A, "models.set_key", {
        "provider": "openai_compatible", "api_key": SECRET, "base_url": "https://llm.example/v1",
        "balanced_model": "mystery"})
    assert not unpriced.ok and unpriced.data["error"] == "unpriced_model"
    assert unpriced.reason == "先把上限改成按 token 设"
    assert len(_egress(composer).calls) == 1
    tier = await bus.dispatch(A, "models.set_tier_models", {"fast_model": "mystery"})
    assert not tier.ok and tier.data["error"] == "unpriced_model"
    assert (await bus.query(A, "models.provider", {}))["provider"] == "openai"
    assert (await bus.dispatch(A, "models.set_tier_models", {"fast_model": "gpt-5.6"})).ok


async def test_usd_cap_refuses_restore_to_unpriced(composer: Composer) -> None:
    """撤回会回到没价格的模型、而此时有按美元的上限：撤回被拒，理由同上。"""
    bus = _bus(composer)
    assert (await bus.dispatch(A, "models.set_key", {
        "provider": "openai_compatible", "api_key": SECRET, "base_url": "https://llm.example/v1",
        "balanced_model": "mystery"})).ok
    second = await _set_key(composer, SECRET_B)
    assert second.ok and second.undo is not None
    await _usd_cap(composer)
    undo = cast("UndoRegistry", composer.port(UndoRegistry))
    refused = await undo.undo(A, second.undo.undo_id)
    assert not refused.ok and refused.data["error"] == "unpriced_model"
    assert refused.reason == "先把上限改成按 token 设"
    assert (await bus.query(A, "models.provider", {}))["provider"] == "openai"


async def test_local_model_counts_as_priced() -> None:
    """回环上的本机模型花费按 0 算，不算「没价格」：按美元的上限下也能换过去、也能设美元上限。"""
    composer = build(allow_private_base_url=True)
    bus = _bus(composer)
    await _usd_cap(composer)
    local = await bus.dispatch(A, "models.set_key", {
        "provider": "openai_compatible", "base_url": "http://127.0.0.1:11434/v1",
        "balanced_model": "llama"})
    assert local.ok
    assert (await bus.dispatch(A, "usage.set_cap", {"amount": "20", "unit": "usd"})).ok


async def test_cap_keeps_near_ratio_when_omitted(composer: Composer) -> None:
    """改上限没给提醒比例：沿用原来的；从没设过上限时默认 0.8。"""
    bus = _bus(composer)
    first = await bus.dispatch(A, "usage.set_cap", {"amount": "10"})
    assert first.data["near_ratio"] == "0.8"
    assert (await bus.dispatch(A, "usage.set_cap", {"amount": "10", "near_ratio": "0.5"})).ok
    raised = await bus.dispatch(A, "usage.set_cap", {"amount": "20"})
    assert raised.ok and raised.data["near_ratio"] == "0.5"
    assert (await bus.query(A, "usage.month", {}))["cap"]["near_ratio"] == "0.5"
