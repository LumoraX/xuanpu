"""L10 真实现过共用契约：``MonthlyBudget``（预算）、``LedgerMeter``（计量）与
``OwnerModelGateway``（网关）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import server.kernel.models.events  # noqa: F401 —— 导入即登记事件模型
from server.kernel.models.budget_policy import MonthlyBudget
from server.kernel.models.gateway import OwnerModelGateway
from server.kernel.models.keys import ProviderSettings
from server.kernel.models.ports import UsagePurpose
from server.kernel.models.providers import load_presets, provider_config
from server.kernel.models.usage import CallRecord, Cap, LedgerMeter, UsageLedger
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.meter_suite import UsageMeterContract
from tests.contracts.models_suite import ModelGatewayContract, UsageBudgetContract
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeMeter
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for
from tests.fakes.secrets import MemorySecretVault
from tests.server.models_usage.fake_provider import FakeEgress

if TYPE_CHECKING:
    from server.kernel.models.ports import (
        BudgetState,
        ModelGateway,
        ModelRequest,
        ModelResponse,
        ProviderInfo,
        UsageBudget,
        UsageMeter,
    )
    from server.kernel.scope import Scope

A = scope_for("own_a")
_SPEND = {"normal": "0", "near_cap": "8", "over_cap": "10"}
PRESETS = load_presets()


def _ledger() -> UsageLedger:
    """造一个全新的账本（内存存储、固定时区、固定时钟）。"""
    clock = FakeClock(datetime(2026, 11, 20, 1, 0, tzinfo=UTC))
    return UsageLedger(MemoryStorage(clock=lambda: clock.now), FakeOwnerProfiles(),
                       clock=lambda: clock.now)


class TestMonthlyBudget(UsageBudgetContract):
    """``MonthlyBudget`` 过预算契约：上限 10 美元，按状态记一笔。"""

    async def make_budget(self, state: BudgetState) -> UsageBudget:
        """上限 10 美元，``state`` 对应的花费记在账上。"""
        ledger = _ledger()
        await ledger.set_cap(A, Cap(Decimal(10), "usd"))
        spend = Decimal(_SPEND[state])
        if spend:
            await ledger.record_call(A, CallRecord(
                purpose=UsagePurpose.OWNER_TASK, tier="fast", provider="p", model="m",
                input_tokens=1, output_tokens=1, search_calls=0, cost_estimate=spend,
                outcome="ok", estimated=False, commission_id=None))
        return MonthlyBudget(ledger)


class TestFakeMeter(UsageMeterContract):
    """``FakeMeter`` 过计量契约。"""

    async def make_meter(self) -> UsageMeter:
        """假计量。"""
        return FakeMeter()

    async def searches(self, meter: UsageMeter, scope: Scope) -> list[tuple[str, str, int]]:
        """读 ``FakeMeter.searches``。"""
        assert isinstance(meter, FakeMeter)
        return [(s.purpose.value, s.provider, s.calls) for s in meter.searches
                if s.owner_id == scope.owner_id]


class TestLedgerMeter(UsageMeterContract):
    """``LedgerMeter`` 过计量契约：从存储里的搜索事件读回。"""

    storage: MemoryStorage

    async def make_meter(self) -> UsageMeter:
        """账本计量；记下它背后的存储，供 ``searches`` 读事件。"""
        clock = FakeClock(datetime(2026, 11, 20, 1, 0, tzinfo=UTC))
        self.storage = MemoryStorage(clock=lambda: clock.now)
        return LedgerMeter(UsageLedger(self.storage, FakeOwnerProfiles(),
                                       clock=lambda: clock.now))

    async def searches(self, meter: UsageMeter, scope: Scope) -> list[tuple[str, str, int]]:
        """读存储里的 ``usage.SearchRecorded`` 事件。"""
        events = await self.storage.read(scope, types=["usage.SearchRecorded"])
        return [(e.payload["purpose"], e.payload["provider"], e.payload["calls"])
                for e in events]


class _LazyGateway:
    """测试内的薄包装：第一次被 ``await`` 时才存好配置（``save`` 是异步的），再转给真网关。"""

    def __init__(self, budget: UsageBudget, *, configured: bool, web_search: bool) -> None:
        """全新的内存存储与保管库；``configured=False`` 时什么都不存。"""
        clock = FakeClock(datetime(2026, 11, 20, 1, 0, tzinfo=UTC))
        storage = MemoryStorage(clock=lambda: clock.now)
        self._settings = ProviderSettings(storage, MemorySecretVault(), PRESETS,
                                          clock=lambda: clock.now)
        ledger = UsageLedger(storage, FakeOwnerProfiles(), clock=lambda: clock.now)
        egress = FakeEgress(hosts={"api.openai.com": ["104.18.6.192"],
                                   "llm.example": ["104.18.7.1"]})
        self._gateway = OwnerModelGateway(
            settings=self._settings, ledger=ledger, budget=budget, gate=TableGate(budget),
            egress=egress, presets=PRESETS, allow_private_base_url=False,
            retry_delay_seconds=0)
        self._pending = configured
        self._web_search = web_search

    async def _seed(self, scope: Scope) -> None:
        """第一次用时存配置：支持搜索用 ``openai``，否则用 ``openai_compatible``。"""
        if not self._pending:
            return
        self._pending = False
        if self._web_search:
            config = provider_config("openai", base_url=None, models=None, presets=PRESETS)
        else:
            config = provider_config("openai_compatible", base_url="https://llm.example/v1",
                                     models={"balanced": "qwen-search"}, presets=PRESETS)
        await self._settings.save(scope, config, "sk-test-contract-0000")

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """存好配置后转给真网关。"""
        await self._seed(scope)
        return await self._gateway.complete(scope, request, purpose=purpose,
                                            commission_id=commission_id)

    async def provider(self, scope: Scope) -> ProviderInfo:
        """存好配置后转给真网关。"""
        await self._seed(scope)
        return await self._gateway.provider(scope)


class TestOwnerModelGateway(ModelGatewayContract):
    """``OwnerModelGateway`` 过网关契约：假出口、按判定表的闸门。"""

    def make_gateway(self, budget: UsageBudget, *, configured: bool = True,
                     web_search: bool = True) -> ModelGateway:
        """造一个第一次用时才存配置的网关。"""
        return _LazyGateway(budget, configured=configured, web_search=web_search)
