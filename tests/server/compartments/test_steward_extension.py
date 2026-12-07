"""成员侧管家扩展与收件箱测试（O3）：过 ``StewardExtensionContract``、私事理由零泄漏与互联分发。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from server.composition import Composer
from server.composition.compartments import add_extension
from server.contexts.governance.compartments.application.service import CompartmentsService
from server.contexts.governance.compartments.forms import command_specs
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.compartments.extension import (
    TOOL_CROSS_USE,
    TOOL_RESPOND,
    CompartmentsStewardExtension,
    RespondAssignmentToolArgs,
    scrub_assignment_response,
)
from server.contexts.steward.compartments.inbox_handlers import (
    INBOX_COLLECTION,
    CompartmentInboxHandlers,
)
from server.contexts.steward.domain.messages import CrossCompartmentCard, OrgItemCard
from server.kernel.commands import InMemoryCommandBus
from server.kernel.commands_deferred import DocumentDeferredStore
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.v2 import V2Config
from server.kernel.config_sections.v3 import V3Config
from server.kernel.events.envelope import EventEnvelope
from server.kernel.gate.seal import SealKey
from server.kernel.scope import OWNER_LABEL, Actor, Compartment, OwnerId
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.fakes.commission import FakeCommission
from tests.fakes.compartments import FakeCompartmentsApi
from tests.fakes.federation import FakeFederationNetwork
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.notify import RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for
from tests.server.steward.turn_rig import A, rig, say

T0 = datetime(2026, 12, 7, 9, tzinfo=UTC)


class TestCompartmentsStewardExtension(StewardExtensionContract):
    """``CompartmentsStewardExtension`` 继承并全过管家扩展契约。"""

    segment = "compartments"

    def make_extension(self) -> CompartmentsStewardExtension:
        """造带预开隔间的扩展实例。"""
        api = FakeCompartmentsApi(lambda: T0)
        return CompartmentsStewardExtension(compartments=lambda: api)

    def register(self, composer: Composer) -> None:
        """走组合模块的 ``add_extension``。"""
        api = FakeCompartmentsApi(lambda: T0)
        add_extension(composer, lambda: api)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """合法工具调用：回应交办。"""
        return (
            TOOL_RESPOND,
            {
                "realm_id": "rlm_1",
                "assignment_id": "asg_1",
                "action": "accepted",
            },
        )

    async def test_off_when_segment_off(self) -> None:
        """第三版或 ``v3.compartments`` 关着时零登记；全开时恰好登记一个。"""
        off_v3 = Composer(V1Config(), v2=V2Config(enabled=True), v3=V3Config(enabled=False))
        self.register(off_v3)
        assert off_v3.extensions(type(self.make_extension())) == ()
        from server.contexts.steward.extensions import StewardExtension

        assert off_v3.extensions(StewardExtension) == ()  # type: ignore[type-abstract]

        off_seg = Composer(
            V1Config(),
            v2=V2Config(enabled=True),
            v3=V3Config.model_validate({"enabled": True, "compartments": {"enabled": False}}),
        )
        self.register(off_seg)
        assert off_seg.extensions(StewardExtension) == ()  # type: ignore[type-abstract]

        on = Composer(V1Config(), v2=V2Config(enabled=True), v3=V3Config(enabled=True))
        self.register(on)
        assert len(on.extensions(StewardExtension)) == 1  # type: ignore[type-abstract]


async def test_private_reason_scrubbed_from_org_envelope() -> None:
    """验收 #4：主人说「明天下午要带孩子去医院，评审推掉改到周四」→ 发往组织的信封零「孩子」「医院」。"""
    now = T0
    storage = MemoryStorage(clock=lambda: now)
    profiles = FakeOwnerProfiles()
    issuer = FakeScopeIssuer()
    comp_svc = CompartmentsService(
        storage=lambda: storage, profiles=lambda: profiles, issuer=lambda: issuer, clock=lambda: now
    )
    fed = FakeFederationNetwork(lambda: now)
    fed.add_owner("own_org_a", "organization", "甲公司")
    fed.add_owner("own_a", "person", "张三")
    org_scope = scope_for("own_org_a")
    invite = await fed.issue_invite(org_scope)
    binding = await fed.accept_invite(A, invite)

    await comp_svc.open_compartment(
        A,
        realm_id=binding.compartment_id,
        display_name="甲公司",
        kind="organization",
        binding_id=binding.binding_id,
        org_owner_id=OwnerId("own_org_a"),
    )

    # 模拟模型把夹带私人看病理由的文本塞进 proposed_time
    raw_args = RespondAssignmentToolArgs(
        realm_id=binding.compartment_id,
        assignment_id="asg_review_1",
        action="reschedule",
        proposed_time="明天下午要带孩子去医院，组织派的那个评审推掉，问能不能改到周四",
    )
    scrubbed = scrub_assignment_response(raw_args)
    assert scrubbed["proposed_time"] == "周四"
    assert "孩子" not in json.dumps(scrubbed, ensure_ascii=False)
    assert "医院" not in json.dumps(scrubbed, ensure_ascii=False)

    # 经命令总线走真命令发往组织，检查 wire_log 的真实信封 JSON 原文
    key = SealKey()
    gate = TableGate(FakeBudget(), table="v3", clock=lambda: now, seal_key=key)
    deferred = DocumentDeferredStore(lambda: storage, clock=lambda: now)
    bus = InMemoryCommandBus(gate, deferred=deferred, clock=lambda: now, seal_key=key, v2=True, v3=True)
    for spec in command_specs(service=lambda: comp_svc, outbox=lambda: fed, registry=lambda: fed):
        bus.register(spec)

    org_member_scope = await issuer.owner(
        OwnerId("own_a"), compartment=Compartment("realm", binding.compartment_id)
    )
    result = await bus.dispatch(org_member_scope, "compartments.respond_assignment", scrubbed)
    assert result.ok is True
    assert result.data["state"] == "reschedule_requested"

    sent_raw = fed.wire_log[-1]
    envelope = json.loads(sent_raw)
    assert envelope["topic"] == "assignment.update"
    assert envelope["payload"] == {
        "assignment_id": "asg_review_1",
        "state": "reschedule_requested",
        "proposed_time": "周四",
    }
    assert "孩子" not in sent_raw
    assert "医院" not in sent_raw


async def test_inbox_handlers_join_assignment_approval_and_purge() -> None:
    """订阅处理：MemberJoined 自动开隔间；交办/拍板落 OrgItemCard；清缓存请求触发退出。"""
    now = T0
    storage = MemoryStorage(clock=lambda: now)
    profiles = FakeOwnerProfiles()
    issuer = FakeScopeIssuer()
    comp_svc = CompartmentsService(
        storage=lambda: storage, profiles=lambda: profiles, issuer=lambda: issuer, clock=lambda: now
    )
    fed = FakeFederationNetwork(lambda: now)
    fed.add_owner("own_org_a", "organization", "星河科技")
    fed.add_owner("own_a", "person", "林梅")
    invite = await fed.issue_invite(scope_for("own_org_a"))
    binding = await fed.accept_invite(A, invite)

    commissions = FakeCommission(clock=lambda: now)
    docs = StewardDocuments(lambda: storage, clock=lambda: now)
    notifier = RecordingNotifier(clock=FakeClock(now), profiles=profiles)
    handlers = CompartmentInboxHandlers(
        compartments=lambda: comp_svc,
        registry=lambda: fed,
        outbox=lambda: fed,
        storage=lambda: storage,
        issuer=lambda: issuer,
        commission=lambda: commissions,
        docs=lambda: docs,
        notifier=lambda: notifier,
        clock=lambda: now,
    )

    # 1. MemberJoined 自动为个人侧开隔间
    joined_env = EventEnvelope(
        event_id="evt_1",
        owner_id=OwnerId("own_a"),
        seq=1,
        type="federation.MemberJoined",
        actor=Actor("system", "federation"),
        label=OWNER_LABEL,
        at=now,
        commission_id=None,
        causation_id=None,
        payload={
            "binding_id": str(binding.binding_id),
            "org_owner_id": "own_org_a",
            "member_owner_id": "own_a",
        },
    )
    await handlers.on_member_joined(joined_env)
    comps = await comp_svc.list_compartments(A)
    assert len(comps) == 1
    assert comps[0].compartment == Compartment("realm", binding.compartment_id)
    assert comps[0].display_name == "星河科技"

    # 2. assignment.dispatch 写 inbox_message 后触发 -> 开委托 + OrgItemCard
    due = (now + timedelta(days=2)).isoformat()
    async with storage.unit_of_work(A) as uow:
        await uow.documents.put(
            A,
            INBOX_COLLECTION,
            "fenv_asg_1",
            {
                "payload": {
                    "assignment_id": "asg_001",
                    "brief": "整理季度预算复核",
                    "seat_name": "财务复核",
                    "due_at": due,
                }
            },
            label=OWNER_LABEL,
            expected_version=None,
        )
    asg_event = EventEnvelope(
        event_id="evt_2",
        owner_id=OwnerId("own_a"),
        seq=2,
        type="federation.EnvelopeReceived",
        actor=Actor("butler", "butler"),
        label=OWNER_LABEL,
        at=now,
        commission_id=None,
        causation_id=None,
        payload={
            "envelope_id": "fenv_asg_1",
            "binding_id": str(binding.binding_id),
            "topic": "assignment.dispatch",
            "sender_owner_id": "own_org_a",
            "summary": "收到组织交办",
        },
    )
    await handlers.on_envelope_received(asg_event)
    comp_scope = await issuer.owner(OwnerId("own_a"), compartment=comps[0].compartment)
    opened = await commissions.open_commissions(comp_scope)
    assert len(opened) == 1 and "预算复核" in opened[0].brief

    # 3. approval.request -> OrgItemCard + 通知；拍板回传零私人上下文
    await handlers.handle_topic(
        A,
        binding_id=binding.binding_id,
        topic="approval.request",
        envelope_id="fenv_apr_1",
        payload={"approval_id": "apr_9", "summary": "采购合同盖章审批", "seat_name": "法务审批"},
    )
    assert len(notifier.sent) == 1
    messages = await docs.recent(A, limit=10)
    org_cards = [c for m in messages for c in m.cards if isinstance(c, OrgItemCard)]
    assert [c.item_kind for c in org_cards] == ["assignment", "approval"]

    env_id = await handlers.send_approval_decision(
        A, realm_id=binding.compartment_id, approval_id="apr_9", approved=True
    )
    assert env_id.startswith("fenv_")
    decision_wire = json.loads(fed.wire_log[-1])
    assert decision_wire["topic"] == "approval.decision"
    assert decision_wire["payload"] == {"approval_id": "apr_9", "decision": "approved"}

    # 4. cache.purge_request -> 自动退出隔间
    await handlers.handle_topic(
        A,
        binding_id=binding.binding_id,
        topic="cache.purge_request",
        envelope_id="fenv_purge_1",
        payload={},
    )
    assert await comp_svc.is_active_compartment(OwnerId("own_a"), comps[0].compartment) is False


async def test_cross_use_tool_emits_cross_compartment_card() -> None:
    """管家调用 ``compartments_cross_use`` 把组织 A 摘要带到私人隔间执行命令 → 停 R14 并出确认卡。"""
    from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
    from server.contexts.steward.application.planner import ToolCall
    from server.contexts.steward.application.progress import TurnProgress
    from server.contexts.steward.application.turn_tools import TurnState
    from server.contexts.steward.extensions import StewardExtensions, TurnHandle

    now = T0
    r = rig()
    storage = r.w.storage
    profiles = FakeOwnerProfiles()
    issuer = FakeScopeIssuer()
    comp_svc = CompartmentsService(
        storage=lambda: storage, profiles=lambda: profiles, issuer=lambda: issuer, clock=lambda: now
    )
    fed = FakeFederationNetwork(lambda: now)
    fed.add_owner("own_org_a", "organization", "A公司")
    fed.add_owner("own_org_b", "organization", "B公司")
    fed.add_owner("own_a", "person", "王五")
    b_a = await fed.accept_invite(A, await fed.issue_invite(scope_for("own_org_a")))
    b_b = await fed.accept_invite(A, await fed.issue_invite(scope_for("own_org_b")))
    await comp_svc.open_compartment(
        A, realm_id="org_a", display_name="A公司", kind="organization",
        binding_id=b_a.binding_id, org_owner_id=OwnerId("own_org_a"),
    )
    await comp_svc.open_compartment(
        A, realm_id="org_b", display_name="B公司", kind="organization",
        binding_id=b_b.binding_id, org_owner_id=OwnerId("own_org_b"),
    )

    key = SealKey()
    gate = TableGate(FakeBudget(), table="v3", clock=lambda: now, seal_key=key)
    deferred = DocumentDeferredStore(lambda: storage, clock=lambda: now)
    bus = InMemoryCommandBus(gate, deferred=deferred, clock=lambda: now, seal_key=key, v2=True, v3=True)
    for spec in command_specs(service=lambda: comp_svc, outbox=lambda: fed, registry=lambda: fed):
        bus.register(spec)

    ext = CompartmentsStewardExtension(compartments=lambda: comp_svc)
    exts = StewardExtensions([ext])
    msg = await say(r, "把我在 A 公司的周报要点发给 B 公司")
    org_b_scope = await issuer.owner(OwnerId("own_a"), compartment=Compartment("realm", "org_b"))
    state = TurnState(scope=org_b_scope, message=msg, progress=TurnProgress(r.docs, org_b_scope, msg.id))
    catalog = ToolCatalog(lambda: bus._commands, allow=())
    turn = TurnHandle(state, ButlerActions(lambda: bus, catalog, v2=True))
    exts.tools(turn)

    out = await exts.handle(
        turn,
        ToolCall(
            "c_x",
            TOOL_CROSS_USE,
            {
                "source_compartment": "realm:org_a",
                "target_command": "compartments.respond_assignment",
                "target_payload": {
                    "realm_id": "org_b",
                    "assignment_id": "asg_b_1",
                    "action": "deliver",
                    "outcome_summary": "A公司周报要点摘要",
                },
                "summary": "把 A 公司周报要点带到 B 公司交办中提交",
            },
            None,
        ),
    )
    assert "R14" in out
    cards = [c for c in state.cards if isinstance(c, CrossCompartmentCard)]
    assert len(cards) == 1
    assert cards[0].from_compartments == ("realm:org_a",)
    assert cards[0].to_compartment == "realm:org_b"
    assert cards[0].state == "waiting"
    assert gate.requests[-1].input_labels and any(
        lab.compartment == Compartment("realm", "org_a") for lab in gate.requests[-1].input_labels
    )
    assert len(fed.wire_log) == 2  # 只有两次 invite.accept，没有发给 B 公司！
