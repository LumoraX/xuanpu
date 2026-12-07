"""命令总线与门后执行对第三版 R14 跨隔间与 R15 组织审批的暂存支持测试（W4-0b Task 4）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import BaseModel

from server.composition import Composer
from server.contexts.governance import events as _events  # noqa: F401 —— 登记治理事件
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.commands import (
    CommandContext,
    CommandResult,
    CommandSpec,
    InMemoryCommandBus,
)
from server.kernel.commands_deferred import DeferredRunner, DocumentDeferredStore
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.v2 import V2Config
from server.kernel.config_sections.v3 import V3Config
from server.kernel.events.memory import InMemoryEventBus
from server.kernel.forms import FormField, FormSpec
from server.kernel.gate.ports import EffectClass, Gate, Origin, UndoHandle
from server.kernel.gate.seal import SealKey
from server.kernel.scope import Actor, Compartment, Label, OwnerId, Scope
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.composition import fake_ports
from tests.fakes.models import FakeBudget
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeOrgAdminVerifier, FakeScopeIssuer

T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
PERSON_ID = OwnerId("own_person_v3")
ORG_ID = OwnerId("own_org_v3")
PERSON = Scope(PERSON_ID, Compartment.private(), Actor("owner", str(PERSON_ID)))
PERSON_BUTLER = Scope(PERSON_ID, Compartment.private(), Actor("butler", "butler"))
ORG_ADMIN = Scope(ORG_ID, Compartment.private(), Actor("owner", str(PERSON_ID)))
ORG_BUTLER = Scope(ORG_ID, Compartment.private(), Actor("butler", "butler"))
REALM_ORG = Compartment("realm", "org_a")
REALM_LABEL = Label(REALM_ORG, "owner")


class _NoteInput(BaseModel):
    """测试命令入参。"""

    title: str


def _form() -> FormSpec:
    """测试表单。"""
    return FormSpec(
        section="matters",
        fields=(
            FormField(name="title", kind="text", label={"zh": "标题", "en": "Title"}, required=True),
        ),
    )


def _harness(*, v3: bool) -> dict[str, Any]:
    """搭一套真闸门、事件总线、暂存、DeferredRunner 与命令总线。"""
    clock = FakeClock(T0)
    storage = MemoryStorage(clock=lambda: clock.now)
    profiles = FakeOwnerProfiles()
    profiles.set(str(ORG_ID), kind="organization", display_name="组织甲")
    org_admins = FakeOrgAdminVerifier()
    org_admins.grant(str(PERSON_ID), str(ORG_ID), display_name="组织甲")
    issuer = FakeScopeIssuer(organizations={str(ORG_ID)}, org_admins=org_admins)
    events = InMemoryEventBus(storage, issuer=issuer)
    scheduler = FakeScheduler(clock, storage, issuer=issuer)
    seal_key = SealKey()
    gate = GovernedGate(
        storage=lambda: storage,
        budget=lambda: FakeBudget(),
        clock=lambda: clock.now,
        table="v3" if v3 else "v2",
        seal_key=seal_key,
        profiles=(lambda: profiles) if v3 else None,
    )
    store = DocumentDeferredStore(lambda: storage, clock=lambda: clock.now)
    bus = InMemoryCommandBus(
        gate,
        deferred=store,
        clock=lambda: clock.now,
        seal_key=seal_key,
        v2=True,
        v3=v3,
        blobs=lambda: storage.blobs,
    )
    runner = DeferredRunner(
        store=store,
        bus=lambda: bus,
        gate=lambda: gate,
        storage=lambda: storage,
        issuer=lambda: issuer,
        scheduler=lambda: scheduler,
        clock=lambda: clock.now,
    )
    events.on("governance.DecisionMade", runner.run_branch, name="commands.deferred_run")
    events.on("governance.DecisionMade", runner.void_branch, name="commands.deferred_void")

    runs: list[tuple[Scope, str, CommandContext]] = []

    async def handle_owner_domain(
        scope: Scope, model: BaseModel, ctx: CommandContext
    ) -> CommandResult:
        """记录执行并交回撤回句柄。"""
        assert isinstance(model, _NoteInput)
        runs.append((scope, model.title, ctx))
        return CommandResult(
            ok=True,
            data={"title": model.title},
            undo=UndoHandle("undo_1", T0 + timedelta(days=30)),
        )

    async def handle_approval(
        scope: Scope, model: BaseModel, ctx: CommandContext
    ) -> CommandResult:
        """记录组织审批执行。"""
        assert isinstance(model, _NoteInput)
        runs.append((scope, model.title, ctx))
        return CommandResult(ok=True, data={"approved": model.title}, receipt_ref="rcp_org_1")

    bus.register(
        CommandSpec(
            name="agenda.create_note",
            input_model=_NoteInput,
            handler=handle_owner_domain,
            form=_form(),
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "记条待办", "en": "Create note"},
            change="create",
        )
    )
    bus.register(
        CommandSpec(
            name="organization.upsert_seat",
            input_model=_NoteInput,
            handler=handle_approval,
            form=_form(),
            effect=EffectClass.APPROVAL,
            title={"zh": "调整席位", "en": "Upsert seat"},
            change="create",
            touches=frozenset({"org_policy"}),
        )
    )
    return {
        "gate": gate,
        "store": store,
        "bus": bus,
        "events": events,
        "runs": runs,
        "storage": storage,
    }


async def test_r14_cross_compartment_waits_and_executes_once_on_approval() -> None:
    """携带跨隔间标签的 ``OWNER_DOMAIN`` 命令在 ``v3=True`` 下命中 R14 暂存，批准后恰好执行 1 次，第二次照样停在 R14。"""
    h = _harness(v3=True)
    bus: InMemoryCommandBus = h["bus"]
    gate: GovernedGate = h["gate"]
    events: InMemoryEventBus = h["events"]
    runs: list[tuple[Scope, str, CommandContext]] = h["runs"]

    # 管家发起跨隔间写入：命中 R14 返 waiting=True
    first = await bus.dispatch(
        PERSON_BUTLER,
        "agenda.create_note",
        {"title": "跨隔间笔记1"},
        labels=(REALM_LABEL,),
        origin=Origin.BUTLER_DRAFTED,
    )
    assert (first.ok, first.waiting) == (False, True)
    assert first.decision_id is not None
    assert runs == []

    # 主人批准：DeferredRunner 恢复并恰好执行一次（重复投递也不二次执行）
    await gate.resolve(PERSON, first.decision_id, approved=True)
    await events.idle()
    events.redeliver(PERSON_ID)
    await events.idle()
    assert len(runs) == 1
    assert runs[0][0] == PERSON_BUTLER
    assert runs[0][1] == "跨隔间笔记1"
    assert (runs[0][2].deferred, runs[0][2].basis, runs[0][2].decision_id) == (
        True,
        "owner_said",
        first.decision_id,
    )

    # 第二次同跨隔间新请求（换主人本人直接发）：照样停在 R14，且批准后主人本人也能门后执行一次
    second = await bus.dispatch(
        PERSON,
        "agenda.create_note",
        {"title": "跨隔间笔记2"},
        labels=(REALM_LABEL,),
    )
    assert (second.ok, second.waiting) == (False, True)
    assert second.decision_id is not None
    assert len(runs) == 1
    await gate.resolve(PERSON, second.decision_id, approved=True)
    await events.idle()
    assert len(runs) == 2
    assert runs[1][0] == PERSON
    assert runs[1][1] == "跨隔间笔记2"

    # 第三次：主人拒绝 → 暂存作废，不执行
    third = await bus.dispatch(
        PERSON_BUTLER,
        "agenda.create_note",
        {"title": "被拒跨隔间"},
        labels=(REALM_LABEL,),
        origin=Origin.BUTLER_DRAFTED,
    )
    assert third.waiting is True and third.decision_id is not None
    await gate.resolve(PERSON, third.decision_id, approved=False)
    await events.idle()
    assert len(runs) == 2
    await events.aclose()


async def test_r15_approval_waits_for_org_admin_and_voids_on_rejection() -> None:
    """组织下的 ``APPROVAL`` 命令停在 R15，管理员批准后恰好执行 1 次，拒绝则暂存作废；管理员亲手调直接放行。"""
    h = _harness(v3=True)
    bus: InMemoryCommandBus = h["bus"]
    gate: GovernedGate = h["gate"]
    events: InMemoryEventBus = h["events"]
    store: DocumentDeferredStore = h["store"]
    runs: list[tuple[Scope, str, CommandContext]] = h["runs"]

    # 组织管家发起 APPROVAL → 停在 R15
    pending = await bus.dispatch(
        ORG_BUTLER,
        "organization.upsert_seat",
        {"title": "财务审批席"},
        labels=(Label(Compartment.private(), "owner"),),
        origin=Origin.BUTLER_DRAFTED,
    )
    assert (pending.ok, pending.waiting) == (False, True)
    assert pending.decision_id is not None
    assert runs == []

    # 组织管理员批准 → 恰好执行一次
    await gate.resolve(ORG_ADMIN, pending.decision_id, approved=True)
    await events.idle()
    events.redeliver(ORG_ID)
    await events.idle()
    assert len(runs) == 1
    assert runs[0][0] == ORG_BUTLER
    assert runs[0][1] == "财务审批席"
    assert (runs[0][2].deferred, runs[0][2].basis) == (True, "owner_said")

    # 另一笔 APPROVAL 管理员拒绝 → 暂存 void、不执行
    to_reject = await bus.dispatch(
        ORG_BUTLER,
        "organization.upsert_seat",
        {"title": "取消席位"},
        labels=(Label(Compartment.private(), "owner"),),
        origin=Origin.BUTLER_DRAFTED,
    )
    assert to_reject.waiting is True and to_reject.decision_id is not None
    await gate.resolve(ORG_ADMIN, to_reject.decision_id, approved=False)
    await events.idle()
    assert len(runs) == 1
    stale = await store.stale(
        ORG_ADMIN, states={"void"}, older_than=T0 + timedelta(days=1)
    )
    assert len(stale) == 1 and stale[0].reason == "rejected"

    # 组织管理员本人直接发起 APPROVAL（不传 origin）→ R15 直接 allow，当场执行
    direct = await bus.dispatch(
        ORG_ADMIN,
        "organization.upsert_seat",
        {"title": "管理员亲手设席"},
    )
    assert (direct.ok, direct.waiting) == (True, False)
    assert len(runs) == 2
    assert runs[1][0] == ORG_ADMIN and runs[1][2].deferred is False
    await events.aclose()


async def test_v3_off_behavior_unchanged_and_composer_wiring() -> None:
    """``v3=False`` 时不触发 R14/R15 暂存路径；``Composer`` 按 ``v3_active()`` 透传 ``v3``。"""
    h = _harness(v3=False)
    bus: InMemoryCommandBus = h["bus"]
    runs: list[tuple[Scope, str, CommandContext]] = h["runs"]

    # v3=False：跨隔间标签走 R3 直接放行（不暂存）
    res_r3 = await bus.dispatch(
        PERSON_BUTLER,
        "agenda.create_note",
        {"title": "v2直接放行"},
        labels=(REALM_LABEL,),
        origin=Origin.BUTLER_DRAFTED,
    )
    assert (res_r3.ok, res_r3.waiting) == (True, False)
    assert len(runs) == 1

    # v3=False：APPROVAL 走 R13 直接拒绝（不暂存）
    res_r13 = await bus.dispatch(
        ORG_BUTLER,
        "organization.upsert_seat",
        {"title": "v2拒绝审批"},
        labels=(Label(Compartment.private(), "owner"),),
        origin=Origin.BUTLER_DRAFTED,
    )
    assert (res_r13.ok, res_r13.waiting) == (False, False)

    # v3=True 必须配 v2=True
    with pytest.raises(ValueError, match="第二版"):
        InMemoryCommandBus(h["gate"], v2=False, v3=True)

    # Composer._make_bus 按 v3_active() 透传 v3
    for v3_on in (False, True):
        ports = fake_ports(v2=True, v3=v3_on)
        ports.pop(Gate, None)
        from server.composition import gate as gate_module
        from server.kernel.commands import CommandBus

        ports.pop(CommandBus, None)
        composer = Composer(
            V1Config(enabled=True),
            overrides=ports,
            v2=V2Config(enabled=True),
            v3=V3Config(enabled=v3_on),
        )
        gate_module.compose(composer)
        composer.finish()
        made = composer.port(CommandBus)
        assert isinstance(made, InMemoryCommandBus)
        assert made._v3 is v3_on  # noqa: SLF001 —— 验证组合根透传开关
