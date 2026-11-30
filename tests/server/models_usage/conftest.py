"""本线测试的共用夹具：可控时钟、内存存储、固定时区的主人资料、账本、预算、保管库与供应商配置。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

import server.kernel.models.events  # noqa: F401 —— 导入即登记事件模型
from server.kernel.models.budget_policy import MonthlyBudget
from server.kernel.models.gateway import OwnerModelGateway
from server.kernel.models.keys import ProviderSettings
from server.kernel.models.providers import load_presets
from server.kernel.models.usage import UsageLedger
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import TableGate
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.secrets import MemorySecretVault
from tests.server.models_usage.fake_provider import FakeEgress

if TYPE_CHECKING:
    from server.kernel.models.ports import UsageBudget

PRESETS = load_presets()
OPENAI_HOST = {"api.openai.com": ["104.18.6.192"]}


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


@pytest.fixture
def vault() -> MemorySecretVault:
    """内存保管库。"""
    return MemorySecretVault()


@pytest.fixture
def settings(storage: MemoryStorage, vault: MemorySecretVault,
             clock: FakeClock) -> ProviderSettings:
    """供应商配置。"""
    return ProviderSettings(storage, vault, PRESETS, clock=lambda: clock.now)


@pytest.fixture
def egress() -> FakeEgress:
    """假出口：OpenAI 与示例兼容主机解析到公网地址。"""
    return FakeEgress(hosts={**OPENAI_HOST, "llm.example": ["104.18.7.1"]})


@pytest.fixture
def gate(budget: UsageBudget) -> TableGate:
    """按判定表判定的闸门。"""
    return TableGate(budget)


def build_gateway(settings: ProviderSettings, ledger: UsageLedger, budget: UsageBudget,
                  gate: TableGate, egress: FakeEgress) -> OwnerModelGateway:
    """造网关（云上配置、重试不等待）。"""
    return OwnerModelGateway(settings=settings, ledger=ledger, budget=budget, gate=gate,
                             egress=egress, presets=PRESETS, allow_private_base_url=False,
                             retry_delay_seconds=0)


@pytest.fixture
def gateway(settings: ProviderSettings, ledger: UsageLedger, budget: UsageBudget,
            gate: TableGate, egress: FakeEgress) -> OwnerModelGateway:
    """真网关。"""
    return build_gateway(settings, ledger, budget, gate, egress)
