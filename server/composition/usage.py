"""组合模块 ``usage``：模型与用量（L10）：密钥、计量与上限。

接上本线的四个端口（``ModelGateway``、``UsageBudget``、``UsageMeter``、``MeteredModelClients``）、
五条设置命令、两条查询与导出。真实现在第一次用到时才造（存储等资源要等应用打开之后才有），
端口交出的是转调它的薄外壳。不声明迁移集合：本线只用通用文档与事件。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.models.budget_policy import MonthlyBudget
from server.kernel.models.forms import UsageServices, commands, queries
from server.kernel.models.gateway import OwnerModelGateway
from server.kernel.models.keys import ProviderSettings, UsageExportable
from server.kernel.models.metered import OwnerMeteredClients
from server.kernel.models.ports import (
    MeteredModelClients,
    ModelGateway,
    UsageBudget,
    UsageMeter,
)
from server.kernel.models.providers import ProviderEgress, TaifengEgress, load_presets
from server.kernel.models.usage import LedgerMeter, UsageLedger
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.secrets import SecretVault
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from decimal import Decimal

    import taifeng

    from server.composition import Composer
    from server.kernel.config_sections.usage import UsageSection
    from server.kernel.models.ports import (
        BudgetState,
        BudgetVerdict,
        ModelRequest,
        ModelResponse,
        ProviderInfo,
        UsagePurpose,
    )
    from server.kernel.scope import Label, Scope


def _now() -> datetime:
    """带时区的当前时间。"""
    return datetime.now(UTC)


class _Built:
    """本线的真实现全家：第一次 ``get()`` 时造，之后复用。"""

    def __init__(self, composer: Composer, section: UsageSection) -> None:
        """记下要用的端口（延迟取）与配置。"""
        self._section = section
        self._storage = composer.require(Storage)
        self._vault = composer.require(SecretVault)
        self._gate = composer.require(Gate)
        self._profiles = composer.require(OwnerProfiles)
        self._undo = composer.require(UndoRegistry)
        self._egress = composer.require(ProviderEgress)
        self._parts: _Parts | None = None

    def get(self) -> _Parts:
        """造（或取已造好的）全套真实现。"""
        if self._parts is None:
            self._parts = self._build()
        return self._parts

    def _build(self) -> _Parts:
        """按配置与已打开的端口接起账本、预算、网关与计量客户端。"""
        presets = load_presets()
        ledger = UsageLedger(self._storage.get(), self._profiles.get(), clock=_now)
        budget = MonthlyBudget(ledger)
        settings = ProviderSettings(self._storage.get(), self._vault.get(), presets, clock=_now)
        gateway = OwnerModelGateway(
            settings=settings, ledger=ledger, budget=budget, gate=self._gate.get(),
            egress=self._egress.get(), presets=presets,
            allow_private_base_url=self._section.allow_private_base_url,
            retry_delay_seconds=self._section.provider_retry_delay_seconds)
        services = UsageServices(settings=settings, ledger=ledger, gateway=gateway,
                                 undo=self._undo.get(), presets=presets)
        return _Parts(services, budget, LedgerMeter(ledger), OwnerMeteredClients(gateway))


class _Parts:
    """造好的真实现。"""

    def __init__(self, services: UsageServices, budget: MonthlyBudget, meter: LedgerMeter,
                 metered: OwnerMeteredClients) -> None:
        """收拢各部件。"""
        self.services = services
        self.budget = budget
        self.meter = meter
        self.metered = metered


class _GatewayFacade:
    """``ModelGateway`` 的外壳：转调真网关。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """调一次模型。"""
        return await self._built.get().services.gateway.complete(
            scope, request, purpose=purpose, commission_id=commission_id)

    async def provider(self, scope: Scope) -> ProviderInfo:
        """主人配的服务商。"""
        return await self._built.get().services.gateway.provider(scope)


class _BudgetFacade:
    """``UsageBudget`` 的外壳：转调月度预算。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    async def admit(self, scope: Scope, purpose: UsagePurpose) -> BudgetVerdict:
        """按用途与本月状态放行。"""
        return await self._built.get().budget.admit(scope, purpose)

    async def state(self, scope: Scope) -> BudgetState:
        """本月用量状态。"""
        return await self._built.get().budget.state(scope)


class _MeterFacade:
    """``UsageMeter`` 的外壳：转调账本计量。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    async def record_search(self, scope: Scope, *, purpose: UsagePurpose, provider: str,
                            calls: int = 1, cost_estimate: Decimal | None,
                            commission_id: str | None = None) -> None:
        """记一次（或几次）搜索。"""
        await self._built.get().meter.record_search(
            scope, purpose=purpose, provider=provider, calls=calls,
            cost_estimate=cost_estimate, commission_id=commission_id)


class _MeteredFacade:
    """``MeteredModelClients`` 的外壳：转调计量客户端工厂。"""

    def __init__(self, built: _Built) -> None:
        """记下延迟造的真实现。"""
        self._built = built

    def client(self, scope: Scope, *, tier: str, purpose: UsagePurpose,
               commission_id: str | None = None,
               input_labels: tuple[Label, ...] = ()) -> taifeng.ModelClient:
        """造一个计量过的客户端。"""
        return self._built.get().metered.client(
            scope, tier=tier, purpose=purpose, commission_id=commission_id,
            input_labels=input_labels)


def compose(composer: Composer) -> None:
    """接上本线：端口外壳、命令、查询与导出。"""
    section = cast("UsageSection", composer.config_section("usage"))
    if ProviderEgress not in composer.ports():
        composer.provide(ProviderEgress, TaifengEgress())
    built = _Built(composer, section)
    composer.provide(ModelGateway, _GatewayFacade(built))
    composer.provide(UsageBudget, _BudgetFacade(built))
    composer.provide(UsageMeter, _MeterFacade(built))
    composer.provide(MeteredModelClients, _MeteredFacade(built))

    def services() -> UsageServices:
        """命令与查询用的服务。"""
        return built.get().services

    for spec in commands(services):
        composer.register_command(spec)
    for query in queries(services):
        composer.register_query(query)
    vault = composer.require(SecretVault)
    composer.register_exportable(UsageExportable(vault.get))


