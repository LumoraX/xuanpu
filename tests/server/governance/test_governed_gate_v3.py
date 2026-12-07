"""真闸门 ``GovernedGate(table="v3")`` 过 ``GateV3Contract`` 与组合根接线验证（W4-0b Task 3）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest

from server.composition import Composer
from server.composition import gate as gate_module
from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import GovernanceDocuments
from server.contexts.governance.api import (
    CounterpartyRule,
    GrantDraft,
    GrantInvalid,
    GrantsApi,
    GrantScope,
)
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.grants.application.factory import build_service, oc_catalog
from server.contexts.governance.grants.domain.model import GrantLimits
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.v2 import V2Config
from server.kernel.config_sections.v3 import V3Config
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    Gate,
    GateFacts,
    GateRequest,
    Origin,
)
from server.kernel.scope import OWNER_LABEL, Actor, Compartment, Scope
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.gate_suite import T0, A, DecisionView
from tests.contracts.gate_v3_suite import GateV3Contract
from tests.fakes.agenda import FakeAgenda
from tests.fakes.composition import fake_ports
from tests.fakes.memory import FakeMemory
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler

if TYPE_CHECKING:
    from server.kernel.gate.ports import GrantLookup, SilencePlanner
    from server.kernel.gate.seal import SealKey
    from server.kernel.models.ports import UsageBudget
    from server.kernel.owner.ports import OwnerProfiles
    from tests.fakes.governance import FakeGrantsApi


class TestGovernedGateV3(GateV3Contract):
    """真闸门开第三版表，过 ``GateV3Contract``。"""

    def _storage_of(self, gate: Gate) -> MemoryStorage:
        """取这个闸门背后的内存存储。"""
        return self._storages[id(gate)]

    def make_gate_v3(
        self,
        budget: UsageBudget,
        *,
        grants: GrantLookup | None,
        silence: SilencePlanner | None,
        profiles: OwnerProfiles | None,
        clock: FakeClock,
        seal_key: SealKey,
    ) -> Gate:
        """造开第三版表的真闸门。"""
        storage = MemoryStorage(clock=lambda: clock.now)
        gate = GovernedGate(
            storage=lambda: storage,
            budget=lambda: budget,
            clock=lambda: clock.now,
            grants=(lambda: grants) if grants is not None else None,
            silence=(lambda: silence) if silence is not None else None,
            profiles=(lambda: profiles) if profiles is not None else None,
            table="v3",
            seal_key=seal_key,
        )
        if not hasattr(self, "_storages"):
            self._storages: dict[int, MemoryStorage] = {}
        self._storages[id(gate)] = storage
        return gate

    def make_gate_v2(
        self,
        budget: UsageBudget,
        *,
        grants: GrantLookup | None,
        silence: SilencePlanner | None,
        clock: FakeClock,
        seal_key: SealKey,
    ) -> Gate:
        """造开第二版表的真闸门。"""
        storage = MemoryStorage(clock=lambda: clock.now)
        gate = GovernedGate(
            storage=lambda: storage,
            budget=lambda: budget,
            clock=lambda: clock.now,
            grants=(lambda: grants) if grants is not None else None,
            silence=(lambda: silence) if silence is not None else None,
            table="v2",
            seal_key=seal_key,
        )
        if not hasattr(self, "_storages"):
            self._storages: dict[int, MemoryStorage] = {}
        self._storages[id(gate)] = storage
        return gate

    async def view(self, gate: Gate, scope: Scope, decision_id: str) -> DecisionView:
        """从存储读判定文档拼统一视图。"""
        found = await GovernanceDocuments().decision(
            self._storage_of(gate).documents, scope, decision_id
        )
        assert found is not None
        d, _ = found
        return DecisionView(
            d.verdict, d.basis, d.grant_id, d.wait_until, d.is_waiting, d.resolution
        )

    async def cross_compartment_events(self, gate: Gate, scope: Scope) -> list[dict[str, Any]]:
        """从事件日志读 ``governance.CrossCompartmentRequested`` 载荷。"""
        events = await self._storage_of(gate).read(
            scope, types={"governance.CrossCompartmentRequested"}
        )
        return [dict(e.payload) for e in events]


def test_composition_gate_selects_v3_table_only_when_v3_active() -> None:
    """``server/composition/gate.py`` 在 ``v3_active()`` 时传 ``table="v3"``，关着时按 v2/v1 选表。"""
    cases = (
        (False, False, "v1"),
        (True, False, "v2"),
        (True, True, "v3"),
    )
    for v2_on, v3_on, expected in cases:
        base = fake_ports(v2=v2_on, v3=v3_on)
        base.pop(Gate, None)
        composer = Composer(
            V1Config(enabled=True),
            overrides=base,
            v2=V2Config(enabled=v2_on),
            v3=V3Config(enabled=v3_on),
        )
        gate_module.compose(composer)
        composer.finish()
        gate = composer.port(Gate)
        assert isinstance(gate, GovernedGate)
        assert gate._table == expected  # noqa: SLF001 —— 验证组合根选中的表名


async def test_peer_counterparty_rule_allowed_only_in_v3() -> None:
    """``CounterpartyRule(kind="peer", ...)`` 在第三版允许提出并匹配同隔间对等方，第二版拒绝。"""
    peer_rule = CounterpartyRule("peer", "peer_org_alpha", "阿尔法组织")
    draft = GrantDraft(
        scope=GrantScope(
            effect="outward",
            actions=("outbound.send_mail",),
            counterparty_rules=(peer_rule,),
            conditions=(),
            until=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
        ),
        summary="发给阿尔法组织的邮件直接发",
        source_message_id=None,
    )
    # 第二版（v3=False）拒收 peer 规则
    ports_v2 = fake_ports(v2=True, v3=False)
    grants_v2 = cast("FakeGrantsApi", ports_v2[GrantsApi])
    with pytest.raises(GrantInvalid):
        await grants_v2.propose(A, draft)

    # 第三版（v3=True）允许提出、确认并匹配同隔间 peer
    ports_v3 = fake_ports(v2=True, v3=True)
    grants_v3 = cast("FakeGrantsApi", ports_v3[GrantsApi])
    proposed = await grants_v3.propose(A, draft)
    active = await grants_v3.confirm(A, proposed.id)
    assert active.state == "active"
    assert await grants_v3.covers(
        A, action="outbound.send_mail", counterparty_id="peer_org_alpha", now=T0
    )
    # 不同隔间里的授权不跨隔间匹配
    other_comp = Scope(A.owner_id, Compartment("realm", "org_b"), Actor("butler", "butler"))
    req_same = GateRequest(
        scope=Scope(A.owner_id, Compartment.private(), Actor("butler", "butler")),
        effect=EffectClass.OUTWARD,
        action="outbound.send_mail",
        target="peer_org_alpha",
        input_labels=(OWNER_LABEL,),
        origin=Origin.BUTLER_DRAFTED,
        summary="给对等方发消息",
        facts=GateFacts(counterparty=(Counterparty("peer_org_alpha", "阿尔法组织"),)),
    )
    req_other = GateRequest(
        scope=other_comp,
        effect=EffectClass.OUTWARD,
        action="outbound.send_mail",
        target="peer_org_alpha",
        input_labels=(OWNER_LABEL,),
        origin=Origin.BUTLER_DRAFTED,
        summary="在别的隔间发消息",
        facts=GateFacts(counterparty=(Counterparty("peer_org_alpha", "阿尔法组织"),)),
    )
    matched_same = await grants_v3.match(req_same, now=T0 + timedelta(hours=1))
    matched_other = await grants_v3.match(req_other, now=T0 + timedelta(hours=1))
    assert matched_same is not None and matched_same.grant_id == active.id
    assert matched_other is None

    # 真 GrantsService 同样在 allow_peer=False 拒收、allow_peer=True 放行且仅匹配同隔间
    clock = FakeClock(T0)
    storage = MemoryStorage(clock=lambda: clock.now)
    profiles = FakeOwnerProfiles()
    agenda = FakeAgenda(storage, profiles=profiles, clock=lambda: clock.now)
    memory = FakeMemory(storage, clock=lambda: clock.now)
    scheduler = FakeScheduler(clock, storage)
    catalog = oc_catalog(frozenset({"outbound.send_mail"}))
    svc_v2 = build_service(
        storage=lambda: storage,
        agenda=lambda: agenda,
        memory=lambda: memory,
        profiles=lambda: profiles,
        scheduler=lambda: scheduler,
        catalog=lambda: catalog,
        clock=lambda: T0,
        limits=GrantLimits(),
        allow_peer=False,
    )
    with pytest.raises(GrantInvalid):
        await svc_v2.propose(A, draft)
    svc_v3 = build_service(
        storage=lambda: storage,
        agenda=lambda: agenda,
        memory=lambda: memory,
        profiles=lambda: profiles,
        scheduler=lambda: scheduler,
        catalog=lambda: catalog,
        clock=lambda: T0,
        limits=GrantLimits(),
        allow_peer=True,
    )
    real_active = await svc_v3.confirm(A, (await svc_v3.propose(A, draft)).id)
    assert (await svc_v3.match(req_same, now=T0 + timedelta(hours=1))) is not None
    assert (await svc_v3.match(req_other, now=T0 + timedelta(hours=1))) is None
    assert real_active.state == "active"
