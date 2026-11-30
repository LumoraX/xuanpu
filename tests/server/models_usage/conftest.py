"""用量账本测试的共用夹具：可控时钟、内存存储、固定时区的主人资料、账本与预算。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

import server.kernel.models.events  # noqa: F401 —— 导入即登记事件模型
from server.kernel.models.budget_policy import MonthlyBudget
from server.kernel.models.usage import UsageLedger
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock


@pytest.fixture
def clock() -> FakeClock:
    """起点 2026-11-20 01:00 UTC 的可控时钟。"""
    return FakeClock(datetime(2026, 11, 20, 1, 0, tzinfo=UTC))


@pytest.fixture
def storage(clock: FakeClock) -> MemoryStorage:
    """用可控时钟的内存存储。"""
    return MemoryStorage(clock=lambda: clock.now)


@pytest.fixture
def profiles() -> FakeOwnerProfiles:
    """默认 Asia/Shanghai 的主人资料。"""
    return FakeOwnerProfiles()


@pytest.fixture
def ledger(storage: MemoryStorage, profiles: FakeOwnerProfiles, clock: FakeClock) -> UsageLedger:
    """用量账本。"""
    return UsageLedger(storage, profiles, clock=lambda: clock.now)


@pytest.fixture
def budget(ledger: UsageLedger) -> MonthlyBudget:
    """按账本放行的月度预算。"""
    return MonthlyBudget(ledger)
