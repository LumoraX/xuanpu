"""给 taifeng 引擎用的计量客户端测试：事件透传并记账、secret 先拒、档位覆盖、预算拒绝。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import taifeng

from server.kernel.models.metered import OwnerMeteredClients
from server.kernel.models.ports import BudgetExceeded, SecretInputRefused, UsagePurpose
from server.kernel.models.providers import provider_config
from server.kernel.scope import Compartment, Label
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.server.models_usage.conftest import PRESETS, build_gateway
from tests.server.models_usage.fake_provider import FakeTurn

if TYPE_CHECKING:
    from server.kernel.models.gateway import OwnerModelGateway
    from server.kernel.models.keys import ProviderSettings
    from server.kernel.models.usage import UsageLedger
    from server.kernel.storage.memory import MemoryStorage
    from tests.fakes.gate import TableGate
    from tests.server.models_usage.fake_provider import FakeEgress

A = scope_for("own_a")
OPENAI = provider_config("openai", base_url=None, models=None, presets=PRESETS)
SECRET = Label(Compartment.private(), "owner", "secret")
REQUEST = taifeng.ApiRequest.model_validate(
    {"model": "fast", "messages": [{"role": "user", "content": "你好"}]})


async def _run(clients: OwnerMeteredClients, *, tier: str, purpose: UsagePurpose,
               commission_id: str | None = None, input_labels: tuple[Label, ...] = (),
               model: str | None = None) -> list[taifeng.ResponseEvent]:
    """造客户端、开会话、收完全部事件。"""
    client = clients.client(A, tier=tier, purpose=purpose, commission_id=commission_id,
                            input_labels=input_labels)
    async with client.session(cancel=taifeng.CancellationToken(), model=model) as session:
        return [event async for event in session.stream(REQUEST)]


async def test_stream_passes_events_and_meters(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress,
        storage: MemoryStorage) -> None:
    """事件原样透传，账本记一条 ModelCalled，用途与委托号对得上。"""
    await settings.save(A, OPENAI, "sk-aaaa-secretkey-1111")
    egress.script = [FakeTurn(text="嗨", input_tokens=7, output_tokens=3)]
    events = await _run(OwnerMeteredClients(gateway), tier="fast",
                        purpose=UsagePurpose.ARTISAN, commission_id="com_9")
    assert [e.kind for e in events] == ["created", "server_model", "text_delta", "completed"]
    recorded = await storage.read(A, types=["usage.ModelCalled"])
    assert len(recorded) == 1
    assert recorded[0].payload["purpose"] == "artisan"
    assert recorded[0].payload["commission_id"] == "com_9"
    assert recorded[0].payload["input_tokens"] == 7


async def test_secret_labels_refused_before_budget(
        settings: ProviderSettings, ledger: UsageLedger, gate: TableGate, egress: FakeEgress,
        storage: MemoryStorage) -> None:
    """input_labels 带 secret：stream 在问预算、过闸、调用之前就拒，什么都不记。"""
    await settings.save(A, OPENAI, "sk-aaaa-secretkey-1111")
    budget = FakeBudget()
    clients = OwnerMeteredClients(build_gateway(settings, ledger, budget, gate, egress))
    with pytest.raises(SecretInputRefused):
        await _run(clients, tier="fast", purpose=UsagePurpose.OWNER_TASK, input_labels=(SECRET,))
    assert budget.asked == []
    assert egress.calls == []
    assert gate.decisions == {}
    assert await storage.read(A, types=["usage.ModelCalled"]) == []


async def test_skill_tier_override(
        gateway: OwnerModelGateway, settings: ProviderSettings, egress: FakeEgress) -> None:
    """session(model=档位名) 覆盖档位；其它名字用 client() 给的档位。"""
    await settings.save(A, OPENAI, "sk-aaaa-secretkey-1111")
    clients = OwnerMeteredClients(gateway)
    await _run(clients, model="deep", tier="fast", purpose=UsagePurpose.OWNER_TASK)
    await _run(clients, model="gpt-whatever", tier="fast", purpose=UsagePurpose.OWNER_TASK)
    assert egress.calls[0].model == OPENAI.models["deep"]
    assert egress.calls[1].model == OPENAI.models["fast"]


async def test_unknown_tier_rejected(gateway: OwnerModelGateway) -> None:
    """client() 的档位不在 TIERS 抛 ValueError。"""
    with pytest.raises(ValueError, match="档位"):
        OwnerMeteredClients(gateway).client(A, tier="huge", purpose=UsagePurpose.OWNER_TASK)


async def test_budget_refusal(settings: ProviderSettings, ledger: UsageLedger, gate: TableGate,
                              egress: FakeEgress) -> None:
    """near_cap 时主动工作被拒。"""
    await settings.save(A, OPENAI, "sk-aaaa-secretkey-1111")
    clients = OwnerMeteredClients(
        build_gateway(settings, ledger, FakeBudget("near_cap"), gate, egress))
    with pytest.raises(BudgetExceeded):
        await _run(clients, tier="fast", purpose=UsagePurpose.PROACTIVE)
    assert egress.calls == []
