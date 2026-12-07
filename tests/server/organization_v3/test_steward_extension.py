"""组织管家扩展 ``OrganizationStewardExtension`` 契约与个人/组织隔离测试。"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, ClassVar

from server.composition import Composer
from server.composition.organization import add_extension
from server.contexts.organization.api import Goal, GoalId, Seat, SeatId
from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
from server.contexts.steward.application.planner import ToolCall
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.application.turn_tools import TurnState
from server.contexts.steward.domain.intent import Intent
from server.contexts.steward.domain.messages import OrgItemCard
from server.contexts.steward.extensions import StewardExtension, StewardExtensions, TurnHandle
from server.contexts.steward.organization.extension import (
    TOOL,
    OrganizationStewardExtension,
)
from server.kernel.commands import CommandResult, CommandSpec, InMemoryCommandBus
from server.kernel.config_sections import V1Config, V2Config, V3Config
from server.kernel.federation.ports import BindingId
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import OWNER_LABEL, OwnerId
from tests.contracts.steward_extension_suite import StewardExtensionContract
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.organization import FakeOrganizationApi
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import scope_for
from tests.server.steward.turn_rig import rig, say

if TYPE_CHECKING:
    from server.contexts.steward.extensions import StewardExtension as ExtProto

T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


class TestOrganizationStewardExtensionContract(StewardExtensionContract):
    """``OrganizationStewardExtension`` 过 ``StewardExtensionContract`` 全部用例。"""

    segment: ClassVar[str] = "organization"

    def make_extension(self) -> ExtProto:
        """在组织主人 ``own_a`` 上构造待测扩展（供契约套件检验工具、上下文、外来隔离与到点轮）。"""
        profiles = FakeOwnerProfiles()
        profiles.set(OwnerId("own_a"), kind="organization", display_name="星火组织")
        org_api = FakeOrganizationApi(profiles=profiles)
        # 在 FakeOrganizationApi 内部登记 own_a 为组织
        from tests.fakes.organization import _Org

        org_api._orgs[OwnerId("own_a")] = _Org(admin="own_a")
        return OrganizationStewardExtension(
            org=lambda: org_api,
            profiles=lambda: profiles,
            clock=lambda: T0,
            is_org_hint=lambda oid: oid == OwnerId("own_a"),
        )

    def register(self, composer: Composer) -> None:
        """第三版 ``organization`` 段生效时才登记。"""
        profiles = FakeOwnerProfiles()
        org_api = FakeOrganizationApi(profiles=profiles)
        add_extension(composer, org=lambda: org_api, profiles=lambda: profiles)

    def sample_call(self) -> tuple[str, dict[str, Any]]:
        """一条合法的 ``organization_dispatch`` 调用。"""
        return TOOL, {"seat_id": "seat_1", "brief": "审核本周报销单"}

    async def test_off_when_segment_off(self) -> None:
        """覆盖基类的第二版开关构造，改为校验第三版 ``v3.organization`` 段开关。"""
        off = Composer(
            V1Config(enabled=True),
            v2=V2Config(enabled=True),
            v3=V3Config.model_validate({"enabled": True, "organization": {"enabled": False}}),
        )
        self.register(off)
        assert off.extensions(StewardExtension) == ()  # type: ignore[type-abstract]

        v3_off = Composer(V1Config(enabled=True), v2=V2Config(enabled=True), v3=V3Config(enabled=False))
        self.register(v3_off)
        assert v3_off.extensions(StewardExtension) == ()  # type: ignore[type-abstract]

        on = Composer(V1Config(enabled=True), v2=V2Config(enabled=True), v3=V3Config(enabled=True))
        self.register(on)
        assert len(on.extensions(StewardExtension)) == 1  # type: ignore[type-abstract]


async def test_personal_owner_gets_zero_tools_zero_context_zero_prompt() -> None:
    """个人主人下：零规则提示词、零上下文、零工具、零领会提醒、无法调用派活工具。"""
    profiles = FakeOwnerProfiles()
    org_api = FakeOrganizationApi(profiles=profiles)
    ext = OrganizationStewardExtension(
        org=lambda: org_api, profiles=lambda: profiles, clock=lambda: T0,
    )
    assert ext.rules() == ""

    person = scope_for("own_person")
    assert await ext.context(person, "帮我看看今天安排") is None

    r = rig()
    msg = await say(r, "帮我把这件事派给财务席位")
    catalog = ToolCatalog(lambda: r.w.bus._commands, allow=())
    state = TurnState(scope=person, message=msg, progress=TurnProgress(r.docs, person, msg.id))
    turn = TurnHandle(state, ButlerActions(lambda: r.w.bus, catalog, v2=True))
    assert ext.planner_tools(turn) == ()
    assert await ext.on_intent(turn, Intent.trivial(msg.text)) is None
    reply = await ext.handle(turn, TOOL, _dispatch_args("seat_1", "测"))
    assert "不是组织玄圃" in reply


async def test_org_owner_context_goal_conflict_and_dispatch_card() -> None:
    """组织主人下：注入目标与席位上下文、检测与第 1 优先级目标冲突生成候选、派活产出 ``OrgItemCard``。"""
    profiles = FakeOwnerProfiles()
    org_api = FakeOrganizationApi(profiles=profiles)
    admin = scope_for("own_admin")
    org_id = await org_api.create_organization(
        admin, display_name="星火组织", locale="zh-CN", timezone="Asia/Shanghai",
    )
    from server.kernel.scope import Actor

    org_scope = scope_for(str(org_id), Actor("owner", "own_admin"))
    s_fin = Seat(SeatId("seat_fin"), "报销审核", "审核日常报销", 24,
                 ("approval.expense",), "member", BindingId("bnd_1"), None, is_approver=True)
    await org_api.upsert_seat(org_scope, s_fin)
    g1 = Goal(GoalId("goal_q4"), "完成年度审计封账", "合规底线",
              date(2026, 12, 15), s_fin.seat_id, "审计报告签发", 1, "active")
    await org_api.set_goal(org_scope, g1)

    ext = OrganizationStewardExtension(
        org=lambda: org_api, profiles=lambda: profiles, clock=lambda: T0,
    )
    assert ext.rules() == ""

    # 1. 上下文注入生效目标与席位，且标签仅为 OWNER_LABEL
    block = await ext.context(org_scope, "临时让报销审核席位先做新供应商调研")
    assert block is not None
    assert block.labels == (OWNER_LABEL,)
    assert any("完成年度审计封账" in line for line in block.lines)
    assert any("报销审核" in line for line in block.lines)

    # 2. 临时插队与第 1 优先级目标撞期 → 生成 conflict 候选并给冲突提醒
    bus = InMemoryCommandBus(TableGate(FakeBudget(), table="v3", clock=lambda: T0))
    from server.contexts.organization.v3.forms import DispatchSeatInput

    async def _fake_dispatch(scope: Any, payload: Any, ctx: Any) -> CommandResult:
        """命令总线里的派活处理。"""
        asg = await org_api.dispatch_to_seat(
            scope, seat_id=SeatId(payload.seat_id), brief=payload.brief,
            commission_id=payload.commission_id, due_at=payload.due_at,
        )
        return CommandResult(ok=True, data={
            "assignment_id": str(asg.assignment_id),
            "seat_id": str(asg.seat_id),
            "state": asg.state,
            "due_at": None,
        })

    bus.register(CommandSpec(
        name="organization.dispatch_seat",
        input_model=DispatchSeatInput,
        handler=_fake_dispatch,
        form=form_from_model(DispatchSeatInput, section="matters"),
        effect=EffectClass.OWNER_DOMAIN,
        change="create",
        undoable=False,
        title={"zh": "派活", "en": "Dispatch"},
    ))
    r = rig()
    msg = await say(r, "临时加塞：让报销审核先做个紧急供应商摸底")
    catalog = ToolCatalog(lambda: bus._commands, allow=("organization.dispatch_seat",))
    state = TurnState(scope=org_scope, message=msg, progress=TurnProgress(r.docs, org_scope, msg.id))
    turn = TurnHandle(state, ButlerActions(lambda: bus, catalog, v2=True))

    hint = await ext.on_intent(turn, Intent.trivial(msg.text))
    assert hint is not None and "完成年度审计封账" in hint
    assert any(c.kind == "conflict" and c.ref == "goal_q4" for c in state.candidates)

    # 3. 组织工具在 context 之后同步可见，并能派活产出 OrgItemCard
    exts = StewardExtensions([ext])
    tools = exts.tools(turn)
    assert [t["name"] for t in tools] == [TOOL]
    out = await exts.handle(turn, ToolCall("c1", TOOL, {
        "seat_id": "seat_fin", "brief": "整理报销单据清单",
    }, None))
    assert "报销审核" in out
    assert any(isinstance(card, OrgItemCard) and card.seat_name == "报销审核" for card in state.cards)


def _dispatch_args(seat_id: str, brief: str) -> Any:
    """构造 ``DispatchSeatArgs``。"""
    from server.contexts.steward.organization.extension import DispatchSeatArgs

    return DispatchSeatArgs(seat_id=seat_id, brief=brief)
