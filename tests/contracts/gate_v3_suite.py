"""第三版闸门判定表 ``table="v3"`` 的契约测试（W4-0 契约稿第 4.2、11 节）。

用法：继承 ``GateV3Contract``，实现四个钩子：

- ``make_gate_v3(budget, *, grants, silence, profiles, clock, seal_key)``；
- ``make_gate_v2(budget, *, grants, silence, clock, seal_key)``（用于核对 v2 行为逐字不变）；
- ``view(gate, scope, decision_id)``；
- ``cross_compartment_events(gate, scope)``（交回 ``CrossCompartmentRequested`` 载荷列表）。

假闸门 ``TableGate(table="v3")`` 与真闸门 ``GovernedGate(table="v3")`` 都必须通过本套件。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.policy import R13_REASON
from server.kernel.gate.policy_v3 import (
    R13_V3_REASON,
    R14_DENY_REASON,
    R14_REASON,
    R15_ADMIN_REASON,
    R15_PERSON_REASON,
    R15_REASON,
    R15_SEAT_REASON,
)
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    GateFacts,
    GateRequest,
    GrantMatch,
    Origin,
    SilenceNotDue,
    SilencePlan,
)
from server.kernel.gate.seal import SealKey
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import (
    EXTERNAL_LABEL,
    OWNER_LABEL,
    Actor,
    Compartment,
    Label,
    OwnerId,
    Scope,
)
from tests.contracts.gate_suite import BUTLER_A, T0, A, DecisionView
from tests.fakes.gate_v2 import FakeGrants, FakeSilence
from tests.fakes.models import FakeBudget
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock

if TYPE_CHECKING:
    from server.kernel.gate.ports import Gate, GrantLookup, Protected, SilencePlanner
    from server.kernel.models.ports import UsageBudget
    from server.kernel.owner.ports import OwnerProfiles

ORG_ID = OwnerId("own_org_v3")
ADMIN_ID = OwnerId("own_admin_v3")
ORG_ADMIN = Scope(ORG_ID, Compartment.private(), Actor("owner", str(ADMIN_ID)))
ORG_BUTLER = Scope(ORG_ID, Compartment.private(), Actor("butler", "butler"))
REALM_A = Compartment("realm", "org_a")
REALM_B = Compartment("realm", "org_b")
REALM_A_LABEL = Label(REALM_A, "owner")

GRANT = GrantMatch("grt_v3_1", "老周的会直接接")
PLAN = SilencePlan(T0 + timedelta(hours=2), T0 + timedelta(hours=1))
FACTS = GateFacts(counterparty=(Counterparty("c:zhou", "老周"),), content=("明天开会",))


def _profiles() -> FakeOwnerProfiles:
    """默认假资料：个人 ``own_a``，组织 ``own_org_v3``。"""
    profiles = FakeOwnerProfiles()
    profiles.set(str(ORG_ID), kind="organization", display_name="测试组织")
    return profiles


class GateV3Contract:
    """第三版闸门契约（只写不跑；真假闸门测试继承本类）。"""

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
        """造一个开第三版判定表的闸门。"""
        raise NotImplementedError

    def make_gate_v2(
        self,
        budget: UsageBudget,
        *,
        grants: GrantLookup | None,
        silence: SilencePlanner | None,
        clock: FakeClock,
        seal_key: SealKey,
    ) -> Gate:
        """造一个开第二版判定表的闸门（核对第二版逐字不变）。"""
        raise NotImplementedError

    async def view(self, gate: Gate, scope: Scope, decision_id: str) -> DecisionView:
        """读判定的统一视图。"""
        raise NotImplementedError

    async def cross_compartment_events(self, gate: Gate, scope: Scope) -> list[dict[str, Any]]:
        """读这位主人的 ``CrossCompartmentRequested`` 事件载荷。"""
        raise NotImplementedError

    @pytest.fixture
    def seal_key(self) -> SealKey:
        """本次测试用的盖戳钥匙。"""
        return SealKey()

    def gate_v3(
        self,
        seal_key: SealKey,
        *,
        grants: GrantLookup | None = None,
        silence: SilencePlanner | None = None,
        profiles: OwnerProfiles | None = None,
        clock: FakeClock | None = None,
    ) -> Gate:
        """按缺省依赖造一个第三版闸门。"""
        return self.make_gate_v3(
            FakeBudget(),
            grants=grants,
            silence=silence,
            profiles=profiles if profiles is not None else _profiles(),
            clock=clock or FakeClock(T0),
            seal_key=seal_key,
        )

    # ---- R14：跨隔间当次确认 ----

    async def test_r14_beats_r3_emits_event_and_blocks_settle(self, seal_key: SealKey) -> None:
        """带组织隔间标签写私人隔间（原本 R3 放行）：命中 R14 confirm、无 wait_until、发事件、禁 settle。"""
        clock = FakeClock(T0)
        gate = self.gate_v3(seal_key, silence=FakeSilence(PLAN), clock=clock)
        req = GateRequest(
            scope=BUTLER_A,
            effect=EffectClass.OWNER_DOMAIN,
            action="agenda.create_todo",
            target=None,
            input_labels=(REALM_A_LABEL,),
            origin=Origin.BUTLER_DRAFTED,
            summary="把组织任务记到私人待办",
            change="create",
            on_silence="do",
            deferral_ref="dfr_r14_1",
        )
        decision = await gate.decide(req)
        assert (decision.verdict, decision.reason, decision.wait_until) == (
            "confirm",
            R14_REASON,
            None,
        )
        events = await self.cross_compartment_events(gate, A)
        assert events == [
            {
                "decision_id": decision.decision_id,
                "from_compartments": ["realm:org_a"],
                "to_compartment": "private",
            }
        ]
        # 哪怕过了久不回时间，跨隔间也不许 settle
        await clock.advance(86400)
        with pytest.raises(SilenceNotDue):
            await gate.settle(BUTLER_A, decision.decision_id, act=True, reason="主人没回")
        # 主人拍板只记 owner_said，第二次同跨隔间新请求仍停在 R14
        await gate.resolve(A, decision.decision_id, approved=True)
        view = await self.view(gate, A, decision.decision_id)
        assert (view.resolution, view.basis) == ("approved", "owner_said")
        second = await gate.decide(replace(req, deferral_ref="dfr_r14_2"))
        assert second.verdict == "confirm"

    async def test_r14_beats_r11_without_calling_grants(self, seal_key: SealKey) -> None:
        """跨隔间先于 R11：哪怕带有效长期授权与久不回，仍停在 R14 且不问授权与久不回。"""
        grants = FakeGrants(GRANT, raise_if_called=True)
        silence = FakeSilence(PLAN)
        gate = self.gate_v3(seal_key, grants=grants, silence=silence)
        req = GateRequest(
            scope=Scope(A.owner_id, REALM_B, Actor("butler", "butler")),
            effect=EffectClass.OUTWARD,
            action="outbound.send_mail",
            target="c:zhou",
            input_labels=(OWNER_LABEL,),
            origin=Origin.BUTLER_DRAFTED,
            summary="把私人内容发到组织B",
            facts=replace(FACTS, carried_labels=(REALM_A_LABEL,)),
            on_silence="do",
            deferral_ref="dfr_r14_3",
        )
        decision = await gate.decide(req)
        assert (decision.verdict, decision.reason, decision.wait_until) == (
            "confirm",
            R14_REASON,
            None,
        )
        assert silence.calls == []
        events = await self.cross_compartment_events(gate, A)
        assert events[-1] == {
            "decision_id": decision.decision_id,
            "from_compartments": ["private", "realm:org_a"],
            "to_compartment": "realm:org_b",
        }

    async def test_r14_without_deferral_denies_and_emits_no_event(
        self, seal_key: SealKey
    ) -> None:
        """无暂存直调（如 SEARCH）带跨隔间标签：直接 deny，不发 CrossCompartmentRequested。"""
        gate = self.gate_v3(seal_key)
        req = GateRequest(
            scope=BUTLER_A,
            effect=EffectClass.SEARCH,
            action="web.search",
            target=None,
            input_labels=(REALM_A_LABEL,),
            origin=Origin.BUTLER_DRAFTED,
            summary="用组织隔间信息搜索",
            change="none",
            purpose=UsagePurpose.OWNER_TASK,
        )
        decision = await gate.decide(req)
        assert (decision.verdict, decision.reason) == ("deny", R14_DENY_REASON)
        assert await self.cross_compartment_events(gate, A) == []

    async def test_r14_allows_once_when_owner_confirmed(self, seal_key: SealKey) -> None:
        """主人本人且 ``cross_compartment_confirmed=True`` 放过 R14 进入 R3。"""
        gate = self.gate_v3(seal_key)
        req = GateRequest(
            scope=A,
            effect=EffectClass.OWNER_DOMAIN,
            action="agenda.create_todo",
            target=None,
            input_labels=(REALM_A_LABEL,),
            origin=Origin.OWNER_SAID,
            summary="主人当次确认跨隔间记待办",
            change="create",
            cross_compartment_confirmed=True,
        )
        decision = await gate.decide(req)
        assert decision.verdict == "allow"

    # ---- R1：保护 plugin / federation / org_policy ----

    @pytest.mark.parametrize("protected", ["plugin", "federation", "org_policy"])
    async def test_r1_blocks_tainted_new_protected_even_on_create(
        self, seal_key: SealKey, protected: Protected
    ) -> None:
        """带外来标签时，哪怕是 ``change="create"``，碰插件/互联/组织制度也一律被 R1 拒绝。"""
        gate = self.gate_v3(seal_key)
        req = GateRequest(
            scope=BUTLER_A,
            effect=EffectClass.OWNER_DOMAIN,
            action="plugins.install",
            target=None,
            input_labels=(EXTERNAL_LABEL,),
            origin=Origin.BUTLER_DRAFTED,
            summary="安装外来提及的插件",
            change="create",
            touches=frozenset({protected}),
        )
        decision = await gate.decide(req)
        assert decision.verdict == "deny"

    # ---- R15：组织审批 ----

    async def test_r15_denied_for_person(self, seal_key: SealKey) -> None:
        """个人主人下 ``APPROVAL`` 直接被 R15 拒绝。"""
        gate = self.gate_v3(seal_key)
        req = GateRequest(
            scope=A,
            effect=EffectClass.APPROVAL,
            action="organization.upsert_seat",
            target=None,
            input_labels=(OWNER_LABEL,),
            origin=Origin.OWNER_SAID,
            summary="个人里发起组织审批",
        )
        decision = await gate.decide(req)
        assert (decision.verdict, decision.reason) == ("deny", R15_PERSON_REASON)

    async def test_r15_org_butler_confirms_without_silence_and_admin_resolves(
        self, seal_key: SealKey
    ) -> None:
        """组织管家发起 ``APPROVAL``：停在 R15 confirm（无 wait_until、禁 settle），组织管理员可 resolve。"""
        clock = FakeClock(T0)
        gate = self.gate_v3(seal_key, silence=FakeSilence(PLAN), clock=clock)
        req = GateRequest(
            scope=ORG_BUTLER,
            effect=EffectClass.APPROVAL,
            action="organization.upsert_seat",
            target=None,
            input_labels=(OWNER_LABEL,),
            origin=Origin.BUTLER_DRAFTED,
            summary="新增报销审批席位",
            on_silence="do",
            deferral_ref="dfr_r15_1",
        )
        decision = await gate.decide(req)
        assert (decision.verdict, decision.reason, decision.wait_until) == (
            "confirm",
            R15_REASON,
            None,
        )
        await clock.advance(86400)
        with pytest.raises(SilenceNotDue):
            await gate.settle(ORG_BUTLER, decision.decision_id, act=True, reason="超时自批")
        # 管家不能拍板
        with pytest.raises(PermissionDeniedError):
            await gate.resolve(ORG_BUTLER, decision.decision_id, approved=True)
        # 组织管理员可以拍板
        await gate.resolve(ORG_ADMIN, decision.decision_id, approved=True)
        view = await self.view(gate, ORG_ADMIN, decision.decision_id)
        assert (view.resolution, view.basis) == ("approved", "owner_said")

    async def test_r15_org_admin_and_seat_seal_allow(self, seal_key: SealKey) -> None:
        """组织管理员亲手批与有效 ``seat_seal`` 均放行；伪造 ``seat_seal`` 落回 confirm。"""
        gate = self.gate_v3(seal_key)
        admin_req = GateRequest(
            scope=ORG_ADMIN,
            effect=EffectClass.APPROVAL,
            action="organization.set_goal",
            target=None,
            input_labels=(OWNER_LABEL,),
            origin=Origin.OWNER_SAID,
            summary="管理员设组织目标",
        )
        d_admin = await gate.decide(admin_req)
        assert (d_admin.verdict, d_admin.basis, d_admin.reason) == (
            "allow",
            "owner_said",
            R15_ADMIN_REASON,
        )
        base_seat = GateRequest(
            scope=ORG_BUTLER,
            effect=EffectClass.APPROVAL,
            action="organization.accept_deliverable",
            target=None,
            input_labels=(OWNER_LABEL,),
            origin=Origin.BUTLER_DRAFTED,
            summary="组织管家验收席位成果",
            deferral_ref="dfr_seat_1",
        )
        valid_seat = replace(base_seat, seat_seal=seal_key.seal_seat(base_seat))
        d_seat = await gate.decide(valid_seat)
        assert (d_seat.verdict, d_seat.basis, d_seat.reason) == (
            "allow",
            "seat_accepted",
            R15_SEAT_REASON,
        )
        # 用 owner_seal 冒充 seat_seal 或用别的钥匙盖的章都必须验不过
        forged_kind = replace(base_seat, seat_seal=seal_key.seal(base_seat))
        assert (await gate.decide(forged_kind)).verdict == "confirm"
        forged_key = replace(base_seat, seat_seal=SealKey().seal_seat(base_seat))
        assert (await gate.decide(forged_key)).verdict == "confirm"

    async def test_org_admin_oc_passes_r10_without_demotion(self, seal_key: SealKey) -> None:
        """第三版里组织管理员亲手发 OC 命令不被 ``screen_owner_said`` 降级，走 R10 放行。"""
        gate = self.gate_v3(seal_key)
        req = GateRequest(
            scope=ORG_ADMIN,
            effect=EffectClass.OUTWARD,
            action="outbound.send_mail",
            target="c:zhou",
            input_labels=(OWNER_LABEL,),
            origin=Origin.OWNER_SAID,
            summary="管理员发组织通知",
            facts=FACTS,
        )
        decision = await gate.decide(req)
        assert (decision.verdict, decision.basis) == ("allow", "owner_said")

    # ---- R13 仅拒 MONEY ----

    async def test_r13_still_denies_money_even_for_org_admin(self, seal_key: SealKey) -> None:
        """组织管理员发起动钱也仍被 R13 拒绝。"""
        gate = self.gate_v3(seal_key)
        req = GateRequest(
            scope=ORG_ADMIN,
            effect=EffectClass.MONEY,
            action="finance.pay",
            target="vendor",
            input_labels=(OWNER_LABEL,),
            origin=Origin.OWNER_SAID,
            summary="组织付款",
        )
        decision = await gate.decide(req)
        assert (decision.verdict, decision.reason) == ("deny", R13_V3_REASON)

    # ---- 第二版逐字不变 ----

    async def test_v2_table_unchanged(self, seal_key: SealKey) -> None:
        """``table="v2"`` 下：组织管理员不能 ``resolve``，``APPROVAL`` 仍按 R13 拒绝。"""
        gate_v2 = self.make_gate_v2(
            FakeBudget(), grants=None, silence=None, clock=FakeClock(T0), seal_key=seal_key
        )
        approval = await gate_v2.decide(
            GateRequest(
                scope=ORG_ADMIN,
                effect=EffectClass.APPROVAL,
                action="organization.set_goal",
                target=None,
                input_labels=(OWNER_LABEL,),
                origin=Origin.OWNER_SAID,
                summary="第二版里发起审批",
            )
        )
        assert (approval.verdict, approval.reason) == ("deny", R13_REASON)
        waiting = await gate_v2.decide(
            GateRequest(
                scope=ORG_BUTLER,
                effect=EffectClass.OUTWARD,
                action="outbound.send_mail",
                target="c:zhou",
                input_labels=(OWNER_LABEL,),
                origin=Origin.BUTLER_DRAFTED,
                summary="第二版对外",
                facts=FACTS,
            )
        )
        assert waiting.verdict == "confirm"
        with pytest.raises(PermissionDeniedError):
            await gate_v2.resolve(ORG_ADMIN, waiting.decision_id, approved=True)


__all__ = ["GateV3Contract"]
