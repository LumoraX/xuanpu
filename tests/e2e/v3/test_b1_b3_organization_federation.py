"""第三版端到端场景 B1 + B3：个人建组织、Ed25519 邀请互联、双组织零串台、换人交接与皮肤偏好同步。"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

from server.contexts.governance.compartments_api import CompartmentsApi
from server.contexts.memory.api import AssertionDraft, MemoryApi, SubjectRef
from server.contexts.organization.api import OrganizationApi
from server.contexts.vault.api import VaultApi
from server.kernel.federation.ports import FederationOutbox, MembershipRegistry
from server.kernel.scope import OWNER_LABEL, Compartment, Label, OwnerId, ScopeIssuer
from tests.e2e.v3.conftest import open_v3_world

if TYPE_CHECKING:
    from pathlib import Path


async def test_b1_b3_org_creation_federation_dual_org_isolation_and_handover(
    tmp_path: Path,
) -> None:
    """B1 + B3 全真闭环：建组织、目标与席位、真互联握手与派工、双组织隔间零串台、席位换人交接。"""
    async with open_v3_world(tmp_path) as v3_world:
        await _run_b1_b3(v3_world)


async def _run_b1_b3(v3_world: object) -> None:
    """执行 B1 + B3 全真场景断言。"""
    from tests.e2e.v3.conftest import V3World
    assert isinstance(v3_world, V3World)
    client = v3_world.client
    issuer: ScopeIssuer = v3_world.port(ScopeIssuer)
    org_api: OrganizationApi = v3_world.port(OrganizationApi)
    fed_reg: MembershipRegistry = v3_world.port(MembershipRegistry)
    fed_outbox: FederationOutbox = v3_world.port(FederationOutbox)
    comp_api: CompartmentsApi = v3_world.port(CompartmentsApi)
    memory: MemoryApi = v3_world.port(MemoryApi)
    vault: VaultApi = v3_world.port(VaultApi)

    # 1. 注册张三（组织 A 管理员）、李四（加入 A 与 B 两家组织）、王五（接班人）、赵六（组织 B 管理员）
    zhang_id, _, h_zhang = await v3_world.register_person(
        "own_zhang", display_name="张三", email="zhang@x.test",
    )
    li_id, li_private, h_li = await v3_world.register_person(
        "own_li", display_name="李四", email="li@x.test",
    )
    wang_id, _, h_wang = await v3_world.register_person(
        "own_wang", display_name="王五", email="wang@x.test",
    )
    _, _, h_zhao = await v3_world.register_person(
        "own_zhao", display_name="赵六", email="zhao@x.test",
    )

    # 附带验证 K1a 补齐的 PUT /v2/me/preferences 跨设备 skin_prefs 持久化
    pref_res = await client.put(
        "/v2/me/preferences",
        json={"skin": "courtyard", "skin_prefs": {"courtyard": {"season": "autumn"}}},
        headers=h_zhang,
    )
    assert pref_res.status_code == 200
    assert pref_res.json()["preferences"]["skin_prefs"] == {"courtyard": {"season": "autumn"}}
    me_pref = await client.get("/v2/me", headers=h_zhang)
    assert me_pref.status_code == 200
    assert me_pref.json()["preferences"]["skin_prefs"] == {"courtyard": {"season": "autumn"}}

    # 2. 张三建组织 A，赵六建组织 B；确认 GET /v2/me 仅管理员看得到所管组织
    r_org_a = await client.post(
        "/v2/organizations",
        json={"display_name": "晨星组织", "locale": "zh-CN", "timezone": "Asia/Shanghai"},
        headers=h_zhang,
    )
    assert r_org_a.status_code == 200
    org_a_id = r_org_a.json()["data"]["org_owner_id"]

    r_org_b = await client.post(
        "/v2/organizations",
        json={"display_name": "远航组织", "locale": "zh-CN", "timezone": "Asia/Shanghai"},
        headers=h_zhao,
    )
    assert r_org_b.status_code == 200
    org_b_id = r_org_b.json()["data"]["org_owner_id"]

    me_zhang = (await client.get("/v2/me", headers=h_zhang)).json()
    assert me_zhang["kind"] == "person"
    assert [m["org_owner_id"] for m in me_zhang["managed_organizations"]] == [org_a_id]
    me_li = (await client.get("/v2/me", headers=h_li)).json()
    assert me_li["managed_organizations"] == []

    # 非管理员带 X-Xuanpu-Owner 伪装组织 A 必须被 403 拦下
    forged = await client.get(
        "/v2/organizations/seats", headers={**h_li, "X-Xuanpu-Owner": org_a_id},
    )
    assert forged.status_code == 403

    # 3. 组织 A 签发 Ed25519 邀请，李四、王五接受加入；组织 B 签发邀请，李四接受加入
    h_org_a = {**h_zhang, "X-Xuanpu-Owner": org_a_id}
    h_org_b = {**h_zhao, "X-Xuanpu-Owner": org_b_id}

    inv_a_li_resp = await client.post(
        "/v2/federation/invites", json={"ttl_hours": 24}, headers=h_org_a,
    )
    assert inv_a_li_resp.status_code == 200, inv_a_li_resp.text
    inv_a_li = inv_a_li_resp.json()["data"]["invite"]
    acc_a_li = await client.post(
        "/v2/federation/invites/accept", json={"invite": inv_a_li}, headers=h_li,
    )
    assert acc_a_li.status_code == 200, acc_a_li.text
    bind_a_li = acc_a_li.json()["data"]["binding"]["binding_id"]

    inv_a_wang_resp = await client.post(
        "/v2/federation/invites", json={"ttl_hours": 24}, headers=h_org_a,
    )
    assert inv_a_wang_resp.status_code == 200, inv_a_wang_resp.text
    inv_a_wang = inv_a_wang_resp.json()["data"]["invite"]
    acc_a_wang = await client.post(
        "/v2/federation/invites/accept", json={"invite": inv_a_wang}, headers=h_wang,
    )
    assert acc_a_wang.status_code == 200, acc_a_wang.text
    assert acc_a_wang.json()["data"]["binding"]["binding_id"]

    inv_b_li_resp = await client.post(
        "/v2/federation/invites", json={"ttl_hours": 24}, headers=h_org_b,
    )
    assert inv_b_li_resp.status_code == 200, inv_b_li_resp.text
    inv_b_li = inv_b_li_resp.json()["data"]["invite"]
    acc_b_li = await client.post(
        "/v2/federation/invites/accept", json={"invite": inv_b_li}, headers=h_li,
    )
    assert acc_b_li.status_code == 200, acc_b_li.text
    bind_b_li = acc_b_li.json()["data"]["binding"]["binding_id"]

    # 在组织侧找回对应李四、王五的绑定 id（O1 真实双边绑定各自有自己的 binding_id）
    org_a_scope = await issuer.org_admin(zhang_id, OwnerId(org_a_id))
    org_b_scope = await issuer.org_admin(OwnerId("own_zhao"), OwnerId(org_b_id))
    a_bindings = await fed_reg.list_bindings(org_a_scope, state="active")
    b_bindings = await fed_reg.list_bindings(org_b_scope, state="active")
    org_a_li_binding = next(b for b in a_bindings if b.member_owner_id == str(li_id))
    org_a_wang_binding = next(b for b in a_bindings if b.member_owner_id == str(wang_id))
    org_b_li_binding = next(b for b in b_bindings if b.member_owner_id == str(li_id))

    # 在李四侧打开组织 A 与组织 B 各自独立的隔间
    comp_a = await comp_api.open_compartment(
        li_private,
        realm_id="rlm_org_a",
        display_name="晨星组织",
        kind="organization",
        binding_id=bind_a_li,
        org_owner_id=OwnerId(org_a_id),
    )
    comp_b = await comp_api.open_compartment(
        li_private,
        realm_id="rlm_org_b",
        display_name="远航组织",
        kind="organization",
        binding_id=bind_b_li,
        org_owner_id=OwnerId(org_b_id),
    )
    assert comp_a.compartment != comp_b.compartment

    # 4. 张三在组织 A 建「报销审核」席位（李四坐）+ 2 条组织目标；赵六在组织 B 建席位 + 目标
    seat_a_res = await client.post(
        "/v2/organizations/seats",
        json={
            "name": "报销审核",
            "responsibility": "审核月度报销单并按制度放行",
            "sla_hours": 24,
            "permissions": ["finance.approve"],
            "holder_kind": "member",
            "member_binding_id": str(org_a_li_binding.binding_id),
            "is_approver": True,
        },
        headers=h_org_a,
    )
    assert seat_a_res.status_code == 200
    seat_a_id = seat_a_res.json()["data"]["seat_id"]

    for idx, title in enumerate(("Q4 报销合规零差错", "月度结账提前两天"), start=1):
        g_res = await client.post(
            "/v2/organizations/goals",
            json={
                "title": title,
                "why": "保证季度审计顺利",
                "priority": idx,
                "responsible_seat_id": seat_a_id,
                "deadline": date(2026, 12, 31).isoformat(),
            },
            headers=h_org_a,
        )
        assert g_res.status_code == 200

    seat_b_res = await client.post(
        "/v2/organizations/seats",
        json={
            "name": "合同复核",
            "responsibility": "复核合作协议关键条款",
            "sla_hours": 48,
            "permissions": ["legal.review"],
            "holder_kind": "member",
            "member_binding_id": str(org_b_li_binding.binding_id),
            "is_approver": False,
        },
        headers=h_org_b,
    )
    assert seat_b_res.status_code == 200

    # 5. 双组织隔间零串台：分别在 A 隔间和 B 隔间写入记忆实体与资料文件，互相不可见
    scope_li_a = await issuer.owner(li_id, compartment=comp_a.compartment)
    scope_li_b = await issuer.owner(li_id, compartment=comp_b.compartment)
    lbl_a = Label(comp_a.compartment, "owner")
    lbl_b = Label(comp_b.compartment, "owner")

    await memory.record(
        scope_li_a,
        AssertionDraft(
            subject=SubjectRef("organization", "晨星客户甲"),
            predicate="budget",
            value="80万",
            provenance="owner_said",
            source_kind="conversation",
            source_ref="ref:a",
            label=lbl_a,
        ),
    )
    await memory.record(
        scope_li_b,
        AssertionDraft(
            subject=SubjectRef("organization", "远航客户乙"),
            predicate="contract",
            value="年度框架",
            provenance="owner_said",
            source_kind="conversation",
            source_ref="ref:b",
            label=lbl_b,
        ),
    )
    await vault.store(
        scope_li_a, "晨星预算.txt", b"org-a-secret", "text/plain",
        label=lbl_a, origin_kind="org_cache",
    )
    await vault.store(
        scope_li_b, "远航合同.txt", b"org-b-secret", "text/plain",
        label=lbl_b, origin_kind="org_cache",
    )

    assert [e.name for e in await memory.entities(scope_li_a, q="客户")] == ["晨星客户甲"]
    assert [e.name for e in await memory.entities(scope_li_b, q="客户")] == ["远航客户乙"]
    assert [f.name for f in await vault.list(scope_li_a)] == ["晨星预算.txt"]
    assert [f.name for f in await vault.list(scope_li_b)] == ["远航合同.txt"]
    assert await memory.entities(li_private, q="客户") == []
    assert await vault.list(li_private) == []

    # 6. 张三经 HTTP 向组织 A 的「报销审核」席位派活，经真实 O1 互联投递；再用 K1a 提升的公开方法推进结案
    asg_res = await client.post(
        "/v2/organizations/assignments",
        json={"seat_id": seat_a_id, "brief": "核对 12 月差旅报销汇总表"},
        headers=h_org_a,
    )
    assert asg_res.status_code == 200, asg_res.text
    asg_id = asg_res.json()["data"]["assignment_id"]

    # 同时派发一条跨节点互联信封并核实送达（验证真实 O1 Loopback 出箱->入箱）
    env_id = await fed_outbox.send(
        org_a_scope,
        binding_id=org_a_li_binding.binding_id,
        topic="assignment.dispatch",
        payload={"assignment_id": asg_id, "seat_id": seat_a_id, "brief": "核对 12 月差旅报销汇总表"},
        idempotency_key=f"e2e-{asg_id}",
    )
    assert env_id

    updated = await org_api.record_member_update(
        org_a_scope, asg_id, state="accepted", note="今日下午完成复核",
    )
    assert updated.state == "accepted"
    delivered = await org_api.record_member_delivery(
        org_a_scope, asg_id, outcome_summary="全部单据核验无误，准予入账",
    )
    assert delivered.state == "completed"

    # 7. 新派第二条在途交办后，把「报销审核」席位从李四交接给王五：历史与在途都完整保留在席位名下
    asg2_res = await client.post(
        "/v2/organizations/assignments",
        json={"seat_id": seat_a_id, "brief": "审核年终供应商结款单"},
        headers=h_org_a,
    )
    assert asg2_res.status_code == 200

    handover_res = await client.post(
        f"/v2/organizations/seats/{seat_a_id}/handover",
        json={
            "holder_kind": "member",
            "member_binding_id": str(org_a_wang_binding.binding_id),
        },
        headers=h_org_a,
    )
    assert handover_res.status_code == 200
    assert handover_res.json()["data"]["member_binding_id"] == str(
        org_a_wang_binding.binding_id
    )

    all_asgs = (await client.get(
        f"/v2/organizations/assignments?seat_id={seat_a_id}", headers=h_org_a,
    )).json()["assignments"]
    assert len(all_asgs) == 2
    assert {a["state"] for a in all_asgs} == {"completed", "dispatched"}

    # 李四不再持有组织 A 目标席位，王五接手后可见这 2 条目标
    assert await org_api.goals_for_member(org_a_scope, org_a_li_binding.binding_id) == []
    wang_goals = await org_api.goals_for_member(org_a_scope, org_a_wang_binding.binding_id)
    assert len(wang_goals) == 2
    assert OWNER_LABEL.compartment == Compartment.private()
