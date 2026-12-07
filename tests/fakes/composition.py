"""把组合根的全部端口接上假实现：``compose_all(config, modules=["tests.fakes.composition"])``。

``server`` 下的代码不 import ``tests``，所以假实现的接线放在这里（``server/composition/fakes.py``
只是占位）。各假实现共用一个内存存储与一只假时钟，测试用 ``composer.port(...)`` 取出来摆布。

``fake_ports(v2=True)``（组合根的第二版开着时，W3-0 契约稿第 11.2 节）另交出第 3 波的八个新端口，
``Gate`` 换成第二版表的 ``TableGate``：长期授权的 ``GrantsApi`` 与 ``GrantLookup`` 是同一个
``FakeGrantsApi``，闸门 R11 记授权用到的事务开在同一份存储上（否则 ``mark_used`` 读不到授权、恒为假）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from server.contexts.agenda.api import AgendaApi
from server.contexts.governance.api import GovernanceApi, GrantsApi
from server.contexts.memory.api import MemoryApi
from server.contexts.steward.commission.api import CommissionApi
from server.contexts.vault.api import VaultApi
from server.contexts.workshop.api import WorkshopApi
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.connectors.outbound import OutboundDirectory
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.connectors.web import WebReader
from server.kernel.events.clock import utc_now
from server.kernel.events.memory import InMemoryEventBus
from server.kernel.events.ports import (
    EventHandlerRegistry,
    EventReader,
    EventSubscriber,
    PresenceTracker,
)
from server.kernel.gate.ports import Gate, GrantLookup, OwnerWords, SilencePlanner, UndoRegistry
from server.kernel.gate.seal import SealKey
from server.kernel.models.ports import Embedder, ModelGateway, UsageBudget, UsageMeter
from server.kernel.notify.ports import Notifier, TransactionalMail
from server.kernel.owner.ports import OwnerBootstrap, OwnerProfiles
from server.kernel.scope import ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from server.kernel.storage.vector import InMemoryVectorIndex, VectorIndex
from server.kernel.workflow.ports import Scheduler
from tests.fakes.agenda import FakeAgenda
from tests.fakes.commission import FakeCommission
from tests.fakes.composition_v3 import v3_ports
from tests.fakes.events import FakePresence
from tests.fakes.gate import FakeOwnerWords, FakeSilence, FakeUndo, TableGate
from tests.fakes.governance import FakeGovernance, FakeGrantsApi
from tests.fakes.memory import FakeMemory
from tests.fakes.models import FakeBudget, FakeEmbedder, FakeMeter, ScriptedModel
from tests.fakes.notify import FakeTransactionalMail, RecordingNotifier
from tests.fakes.outbound import FakeOutboundDirectory
from tests.fakes.owner import FakeOwnerBootstrap, FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer
from tests.fakes.secrets import MemorySecretVault
from tests.fakes.sources import FakeSourceDirectory
from tests.fakes.vault import FakeVault
from tests.fakes.web import FakeWebReader
from tests.fakes.workshop import FakeWorkshop

if TYPE_CHECKING:
    from collections.abc import Callable, Collection

    from server.composition import Composer

START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
"""假时钟的起点。"""

OC_COMMANDS = frozenset({"outbound.send_mail", "outbound.send_message", "outbound.send_invite",
                         "outbound.respond_invite"})
"""对外发送与回复的四个命令名（长期授权只认这几条，开工前收口 C3）。"""


def _v2_ports(storage: MemoryStorage, budget: FakeBudget, profiles: FakeOwnerProfiles,
              agenda: FakeAgenda, memory: FakeMemory,
              now: Callable[[], datetime], *, v3: bool = False,
              seal_key: SealKey | None = None) -> dict[type[Any], object]:
    """第二、三版的治理与对外假端口与第二/三版表的闸门（``Gate`` 覆盖第一版的那把，命令总线与撤回接它）。"""
    grants = FakeGrantsApi(storage, agenda, memory, clock=now, profiles=profiles,
                           oc_actions=OC_COMMANDS, allow_peer=v3)
    silence = FakeSilence()
    # 闸门记授权用到的事务与授权共用同一份存储：mark_used 才读得到授权
    gate = TableGate(budget, grants=grants, silence=silence, table="v3" if v3 else "v2",
                     clock=now, storage=storage, profiles=profiles if v3 else None,
                     seal_key=seal_key)
    return {
        Gate: gate,
        OutboundDirectory: FakeOutboundDirectory(),
        WebReader: FakeWebReader({}, gate=gate),
        Embedder: FakeEmbedder(budget=budget),
        VectorIndex: InMemoryVectorIndex(),
        GrantsApi: grants,
        GrantLookup: grants,
        SilencePlanner: silence,
        OwnerWords: FakeOwnerWords(),
    }


def fake_ports(*, v2: bool = False, v3: bool = False) -> dict[type[Any], object]:
    """造一整套互相接好的假实现，以端口类型为键。

    ``v2`` 时另接第 3 波的新端口，``v3`` 时再接第 4 波的（``tests.fakes.composition_v3``）。
    """
    clock = FakeClock(START)

    def now() -> datetime:
        """假时钟的当前时间。"""
        return clock.now

    storage = MemoryStorage(clock=now)
    issuer = FakeScopeIssuer()
    budget = FakeBudget()
    profiles = FakeOwnerProfiles()
    agenda = FakeAgenda(storage, profiles=profiles, clock=now)
    memory = FakeMemory(storage, clock=now)
    seal_key = SealKey() if v3 else None
    extra = _v2_ports(storage, budget, profiles, agenda, memory, now, v3=v3,
                      seal_key=seal_key) if v2 else {}
    if v3:
        extra |= v3_ports(profiles, now)
    gate = cast("Gate", extra[Gate]) if v2 else TableGate(budget)
    if v3 and v2:
        deferred = DocumentDeferredStore(lambda: storage, clock=now)
        bus = InMemoryCommandBus(
            gate, deferred=deferred, owner_words=cast("OwnerWords", extra[OwnerWords]),
            clock=now, seal_key=seal_key, v2=True, v3=True, blobs=lambda: storage.blobs)
    else:
        bus = InMemoryCommandBus(gate)
    events = InMemoryEventBus(storage, issuer=issuer)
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
        AgendaApi: agenda,
        MemoryApi: memory,
        WorkshopApi: FakeWorkshop(storage),
        CommissionApi: FakeCommission(storage, clock=now),
        GovernanceApi: FakeGovernance(storage),
        VaultApi: FakeVault(storage),
    } | extra


def wire(composer: Composer, *, without: Collection[type[Any]] = (), v2: bool = False,
         v3: bool = False) -> None:
    """把假实现交给组合根；``without`` 里的端口不接（测缺端口用），``v2``、``v3`` 时连新端口
    一起接。"""
    for port_type, impl in fake_ports(v2=v2, v3=v3).items():
        if port_type not in without:
            composer.provide(port_type, impl)


def compose(composer: Composer) -> None:
    """接上全部假实现；组合根的第二、三版开着时连新端口一起接。"""
    wire(composer, v2=composer.v2_active(), v3=composer.v3_active())
