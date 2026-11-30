"""L10 真实现过共用契约：``MonthlyBudget``（预算）与 ``LedgerMeter``（计量）。"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import server.kernel.models.events  # noqa: F401 —— 导入即登记事件模型
from server.kernel.models.budget_policy import MonthlyBudget
from server.kernel.models.ports import UsagePurpose
from server.kernel.models.usage import CallRecord, Cap, LedgerMeter, UsageLedger
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.meter_suite import UsageMeterContract
from tests.contracts.models_suite import UsageBudgetContract
from tests.fakes.models import FakeMeter
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.models.ports import BudgetState, UsageBudget, UsageMeter
    from server.kernel.scope import Scope

A = scope_for("own_a")
_SPEND = {"normal": "0", "near_cap": "8", "over_cap": "10"}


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
