"""把组合根的全部端口接上假实现：``compose_all(config, modules=["tests.fakes.composition"])``。

``server`` 下的代码不 import ``tests``，所以假实现的接线放在这里（``server/composition/fakes.py``
只是占位）。各假实现共用一个内存存储与一只假时钟，测试用 ``composer.port(...)`` 取出来摆布。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.api import AgendaApi
from server.contexts.governance.api import GovernanceApi
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.vault.api import VaultApi
from server.contexts.workshop.api import WorkshopApi
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.events.clock import utc_now
from server.kernel.events.memory import InMemoryEventBus
from server.kernel.events.ports import (
    EventHandlerRegistry,
    EventReader,
    EventSubscriber,
    PresenceTracker,
)
from server.kernel.gate.ports import Gate, UndoRegistry
from server.kernel.models.ports import ModelGateway, UsageBudget, UsageMeter
from server.kernel.notify.ports import Notifier, TransactionalMail
from server.kernel.owner.ports import OwnerBootstrap, OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from server.kernel.workflow.ports import Scheduler
from tests.fakes.agenda import FakeAgenda
from tests.fakes.commission import FakeCommission
from tests.fakes.events import FakePresence
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.governance import FakeGovernance
from tests.fakes.memory import FakeMemory
from tests.fakes.models import FakeBudget, FakeMeter, ScriptedModel
from tests.fakes.notify import FakeTransactionalMail, RecordingNotifier
from tests.fakes.owner import FakeOwnerBootstrap, FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer
from tests.fakes.secrets import MemorySecretVault
from tests.fakes.sources import FakeSourceDirectory
from tests.fakes.vault import FakeVault
from tests.fakes.workshop import FakeWorkshop

if TYPE_CHECKING:
    from collections.abc import Collection

    from server.composition import Composer

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
"""假时钟的起点。"""


def fake_ports() -> dict[type[Any], object]:
    """造一整套互相接好的假实现，以端口类型为键。"""
    clock = FakeClock(START)

    def now() -> datetime:
        """假时钟的当前时间。"""
        return clock.now

    storage = MemoryStorage(clock=now)
    issuer = FakeScopeIssuer()
    budget = FakeBudget()
    gate = TableGate(budget)
    bus = InMemoryCommandBus(gate)
    events = InMemoryEventBus(storage, issuer=issuer)
    profiles = FakeOwnerProfiles()
    return {
        # 组合模块的钟用墙上时间：真定时、真分发要按真时间走；要钉住时间的用例经 overrides 换
        WallClock: utc_now,
        Storage: storage,
        EventReader: storage,
        EventSubscriber: events,
        EventHandlerRegistry: events,
        PresenceTracker: FakePresence(),
        Scheduler: FakeScheduler(clock, storage, issuer=issuer),
        ScopeIssuer: issuer,
        Gate: gate,
        CommandBus: bus,
        UndoRegistry: FakeUndo(clock, bus),
        UsageBudget: budget,
        UsageMeter: FakeMeter(),
        ModelGateway: ScriptedModel(budget=budget),
        Notifier: RecordingNotifier(clock=clock, profiles=profiles),
        TransactionalMail: FakeTransactionalMail(),
        SourceDirectory: FakeSourceDirectory(),
        OwnerProfiles: profiles,
        OwnerBootstrap: FakeOwnerBootstrap(),
        SecretVault: MemorySecretVault(),
        AgendaApi: FakeAgenda(storage, profiles=profiles, clock=now),
        MemoryApi: FakeMemory(storage, clock=now),
        WorkshopApi: FakeWorkshop(storage),
        CommissionApi: FakeCommission(storage, clock=now),
        GovernanceApi: FakeGovernance(storage),
        VaultApi: FakeVault(storage),
    }


def wire(composer: Composer, *, without: Collection[type[Any]] = ()) -> None:
    """把假实现交给组合根；``without`` 里的端口不接（测缺端口用）。"""
    for port_type, impl in fake_ports().items():
        if port_type not in without:
            composer.provide(port_type, impl)


def compose(composer: Composer) -> None:
    """接上全部假实现。"""
    wire(composer)
