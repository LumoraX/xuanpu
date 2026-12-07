"""双组织完全隔离与跨隔间闸门 R14 集成测试（O3 验收 #2、#3）。

验证：
1. 同一主人加入组织 A 与组织 B：在 A 隔间记的实体、断言、关系与资料库文件，在私人隔间与 B 隔间的
   ``MemoryApi.find / related / semantic / entities`` 与 ``VaultApi.list / get`` 中全部不可见；
2. 先对 B 组织建立有效长期授权（``CounterpartyRule(kind="peer", ref=binding_b)``），再让管家携带
   A 组织标签向 B 发回执：真闸门 ``GovernedGate(table="v3")`` 必判 ``confirm``、规则 ``R14``、
   ``wait_until is None``（长期授权 R11 绕不过），发出 ``governance.CrossCompartmentRequested``；
3. 主人批准当次判定后 ``bus.resume`` 恰好发往 B 组织 1 次；紧接着第二次跨隔间请求照样停在 ``R14``！
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.governance.api import (
    CounterpartyRule,
    GrantDraft,
    GrantScope,
)
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.compartments.application.service import CompartmentsService
from server.contexts.governance.compartments.forms import command_specs
from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.memory.application.service import MemoryService
from server.contexts.vault.application.service import VaultService
from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.errors import NotFoundError
from server.kernel.gate.ports import Origin
from server.kernel.gate.seal import SealKey
from server.kernel.scope import Actor, Compartment, Label, OwnerId
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.agenda import FakeAgenda
from tests.fakes.federation import FakeFederationNetwork
from tests.fakes.governance import FakeGrantsApi
from tests.fakes.memory import FakeMemory
from tests.fakes.models import FakeBudget
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeScopeIssuer, scope_for

T0 = datetime(2026, 12, 7, 10, tzinfo=UTC)


async def test_two_orgs_memory_and_vault_strictly_isolated() -> None:
    """验收 #2：组织 A 隔间里的断言、关系与文件，在私人隔间和组织 B 隔间全部返回空/不可见。"""
    storage = MemoryStorage(clock=lambda: T0)
    issuer = FakeScopeIssuer()
    mem = MemoryService(storage=lambda: storage, clock=lambda: T0, relation_map=True)
    vault = VaultService(storage, clock=lambda: T0)

    priv = await issuer.owner(OwnerId("own_a"))
    comp_a = Compartment("realm", "org_a")
    comp_b = Compartment("realm", "org_b")
    scope_a = await issuer.owner(OwnerId("own_a"), compartment=comp_a)
    scope_b = await issuer.owner(OwnerId("own_a"), compartment=comp_b)

    label_a = Label(comp_a, "owner")
    label_b = Label(comp_b, "owner")

    # 在组织 A 写入记忆断言、关系与缓存文件
    a_ent = await mem.entities_svc.create(
        scope_a, kind="person", name="陈总A", label=label_a
    )
    a_org = await mem.entities_svc.create(
        scope_a, kind="organization", name="甲公司秘密项目", label=label_a
    )
    await mem.record(
        scope_a,
        AssertionDraft(
            subject=a_ent.id,
            predicate="works_at",
            value=a_org.id,
            provenance="owner_said",
            source_kind="conversation",
            source_ref=None,
            label=label_a,
        ),
    )
    await mem.record(
        scope_a,
        AssertionDraft(
            subject=SubjectRef("person", "陈总A"),
            predicate="note.周报",
            value="甲公司三季度定价底牌为 88 万",
            provenance="owner_said",
            source_kind="conversation",
            source_ref=None,
            label=label_a,
        ),
    )
    file_a = await vault.store(
        scope_a,
        "org_a_weekly.md",
        b"# Org A Secret Weekly",
        "text/markdown",
        label=label_a,
        origin_kind="org_cache",
    )

    # 在组织 B 写一条独立数据，确认 B 自己可见
    await mem.record(
        scope_b,
        AssertionDraft(
            subject=SubjectRef("person", "刘总B"),
            predicate="note.进度",
            value="乙公司方案评审中",
            provenance="owner_said",
            source_kind="conversation",
            source_ref=None,
            label=label_b,
        ),
    )

    # 组织 A 内可见
    assert len(await mem.find(scope_a, text="定价底牌")) == 1
    assert len(await mem.semantic(scope_a, "定价底牌")) == 1
    assert len(await mem.related(scope_a, entity_id=a_ent.id)) == 1
    assert [f.id for f in await vault.list(scope_a)] == [file_a.id]

    # 私人隔间与组织 B 隔间全部返回空，且按 ID 也读不到 A 的实体、文件
    for other in (priv, scope_b):
        assert await mem.find(other, text="定价底牌") == []
        assert await mem.semantic(other, "定价底牌") == []
        assert await mem.related(other, entity_id=a_ent.id) == []
        assert await mem.entity(other, a_ent.id) is None
        assert await mem.entities(other, q="陈总A") == []
        assert await vault.list(other) == []
        with pytest.raises(NotFoundError):
            await vault.get(other, file_a.id)


async def test_cross_compartment_hits_r14_bypasses_grant_r11_and_one_shot_only() -> None:
    """验收 #3：有对 B 的长期授权 R11，带 A 隔间标签发往 B 仍停 R14（无 wait_until），批一次只放一次。"""
    now = T0
    storage = MemoryStorage(clock=lambda: now)
    profiles = FakeOwnerProfiles()
    issuer = FakeScopeIssuer()
    comp_svc = CompartmentsService(
        storage=lambda: storage, profiles=lambda: profiles, issuer=lambda: issuer, clock=lambda: now
    )
    fed = FakeFederationNetwork(lambda: now)
    fed.add_owner("own_org_a", "organization", "A公司")
    fed.add_owner("own_org_b", "organization", "B公司")
    fed.add_owner("own_a", "person", "赵敏")

    priv = await issuer.owner(OwnerId("own_a"))
    binding_a = await fed.accept_invite(priv, await fed.issue_invite(scope_for("own_org_a")))
    binding_b = await fed.accept_invite(priv, await fed.issue_invite(scope_for("own_org_b")))
    await comp_svc.open_compartment(
        priv, realm_id="org_a", display_name="A公司", kind="organization",
        binding_id=binding_a.binding_id, org_owner_id=OwnerId("own_org_a"),
    )
    await comp_svc.open_compartment(
        priv, realm_id="org_b", display_name="B公司", kind="organization",
        binding_id=binding_b.binding_id, org_owner_id=OwnerId("own_org_b"),
    )

    # 先给 B 组织建一条生效的长期授权（R11）
    grants = FakeGrantsApi(
        storage,
        FakeAgenda(),
        FakeMemory(),
        clock=lambda: now,
        profiles=profiles,
        oc_actions=frozenset({"compartments.respond_assignment"}),
        allow_peer=True,
    )
    scope_b = await issuer.owner(OwnerId("own_a"), compartment=Compartment("realm", "org_b"))
    proposed = await grants.propose(
        scope_b,
        GrantDraft(
            scope=GrantScope(
                effect="outward",
                actions=("compartments.respond_assignment",),
                counterparty_rules=(CounterpartyRule("peer", str(binding_b.binding_id), "B公司"),),
                conditions=(),
                until=now + timedelta(days=30),
            ),
            summary="允许向 B 公司回传交办状态",
            source_message_id=None,
        ),
    )
    await grants.confirm(scope_b, proposed.id)

    # 真 GovernedGate(table="v3") + 命令总线 v3=True
    key = SealKey()
    gate = GovernedGate(
        storage=lambda: storage,
        budget=lambda: FakeBudget(),
        clock=lambda: now,
        table="v3",
        seal_key=key,
        grants=lambda: grants,
        profiles=lambda: profiles,
    )
    deferred = DocumentDeferredStore(lambda: storage, clock=lambda: now)
    bus = InMemoryCommandBus(
        gate, deferred=deferred, clock=lambda: now, seal_key=key, v2=True, v3=True
    )
    for spec in command_specs(service=lambda: comp_svc, outbox=lambda: fed, registry=lambda: fed):
        bus.register(spec)

    butler_b = scope_b.as_actor(Actor("butler", "butler"))
    label_a = Label(Compartment("realm", "org_a"), "owner")
    label_b = Label(Compartment("realm", "org_b"), "owner")
    wire_before = len(fed.wire_log)

    # 1) 第一次跨隔间请求：带 A 组织标签发往 B -> 必须停在 R14（长期授权 R11 绕不过），wait_until 为 None
    res1 = await bus.dispatch(
        butler_b,
        "compartments.respond_assignment",
        {
            "realm_id": "org_b",
            "assignment_id": "asg_b_1",
            "action": "deliver",
            "outcome_summary": "依据 A 资料整理的要点",
        },
        labels=(label_b, label_a),
        origin=Origin.BUTLER_DRAFTED,
        idempotency_key="cross-1",
    )
    assert res1.ok is False and res1.waiting is True and res1.decision_id is not None
    assert "wait_until" not in res1.data
    assert len(fed.wire_log) == wire_before

    # 检查事件日志：GateDecided 命中 R14 且发出了 CrossCompartmentRequested
    all_events = await storage.read(priv)
    decided = [e for e in all_events if e.type == "governance.GateDecided"
               and e.payload["decision_id"] == res1.decision_id]
    assert len(decided) == 1
    assert decided[0].payload["rule"] == "R14"
    assert decided[0].payload["verdict"] == "confirm"
    assert decided[0].payload.get("wait_until") is None
    cross_evts = [e for e in all_events if e.type == "governance.CrossCompartmentRequested"
                  and e.payload["decision_id"] == res1.decision_id]
    assert len(cross_evts) == 1
    assert cross_evts[0].payload["from_compartments"] == ["realm:org_a"]
    assert cross_evts[0].payload["to_compartment"] == "realm:org_b"

    # 2) 主人批准当次判定 → 门后执行恰好发出 1 次
    await gate.resolve(scope_b, res1.decision_id, approved=True)
    waiting_item = await deferred.waiting_for_key(scope_b, "cross-1")
    assert waiting_item is not None
    resumed = await bus.resume(
        scope_b, waiting_item.id, decision_id=res1.decision_id, basis="owner_said"
    )
    assert resumed.ok is True
    assert len(fed.wire_log) == wire_before + 1

    # 3) 紧接着第二次跨隔间请求：照样再次停在 R14（上一次批准不留任何长期授权）
    res2 = await bus.dispatch(
        butler_b,
        "compartments.respond_assignment",
        {
            "realm_id": "org_b",
            "assignment_id": "asg_b_2",
            "action": "deliver",
            "outcome_summary": "第二份跨隔间要点",
        },
        labels=(label_b, label_a),
        origin=Origin.BUTLER_DRAFTED,
        idempotency_key="cross-2",
    )
    assert res2.ok is False and res2.waiting is True and res2.decision_id is not None
    assert "wait_until" not in res2.data
    decided2 = [e for e in await storage.read(priv)
                if e.type == "governance.GateDecided"
                and e.payload["decision_id"] == res2.decision_id]
    assert decided2[0].payload["rule"] == "R14"
    assert len(fed.wire_log) == wire_before + 1
