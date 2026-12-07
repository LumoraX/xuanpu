"""试点旧租户幂等迁移器与 ``xuanpu migrate-orgs`` CLI 测试（O3 验收 #6）。

构造含 2 个部门、2 个岗位、1 条审批策略、3 名活跃员工（含 1 名 ``tenant_admin``）、1 个共享事项与
1 条在途交接的旧租户夹具：
1. 首次迁移产出 1 个 ``organization`` 主人、对应席位（含审批席位）、3 条 ``active`` 互联绑定与
   3 个组织隔间、对应组织交办，对账报告 ``ok=True``、``diff_count == 0``；
2. 重跑第二次 100% 幂等：不重复建组织、不重复建席位、不重复建绑定与交办；
3. 多位活跃管理员时 ``--dry-run`` 列出全部候选并标 ``requires_admin_choice=True``，不指定
   ``--admin-user`` 执行 ``apply`` 被拒，显式指定后顺利完成；
4. 命令行 ``xuanpu migrate-orgs`` 自动发现并解析全部选项。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from cli.main import build_parser
from server.contexts.governance.compartments.application.service import CompartmentsService
from server.contexts.organization.approvals.models import (
    ApprovalPolicy,
    FrozenSelector,
    PolicyRevision,
)
from server.contexts.organization.directory.models import Membership, OrgUnit, Position
from server.contexts.organization.handoffs.models import Handoff
from server.contexts.organization.legacy_migration.migrator import TenantToOrgMigrator
from server.contexts.organization.shared_matters.models import (
    SharedAccessGrant,
    SharedMatter,
    SharedMember,
)
from server.kernel.errors import InvalidRequestError
from server.kernel.export import LegacyLink
from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.domain import Owner
from server.kernel.owner.identity.memory import InMemoryIdentityStore
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.tenancy import Tenant
from server.kernel.scope import OwnerId
from server.kernel.storage.controlplane.memory import InMemoryControlPlane
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.federation import FakeFederationNetwork
from tests.fakes.organization import FakeOrganizationApi
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeScopeIssuer

T0 = datetime(2026, 12, 7, 12, tzinfo=UTC)


async def _seed_pilot_fixture(
    *,
    two_admins: bool = False,
) -> tuple[
    TenantToOrgMigrator,
    MemoryOwnerDirectory,
    FakeOrganizationApi,
    FakeFederationNetwork,
    CompartmentsService,
    FakeScopeIssuer,
]:
    """构造 2 部门、3 员工（含在途交接与审批策略）的试点旧租户夹具。"""
    control = InMemoryControlPlane()
    identity = InMemoryIdentityStore(control)
    control.coordination_store.bind_identity(identity)
    directory = MemoryOwnerDirectory()
    storage = MemoryStorage(clock=lambda: T0)
    profiles = FakeOwnerProfiles()
    issuer = FakeScopeIssuer()
    org_api = FakeOrganizationApi(profiles=profiles)
    fed = FakeFederationNetwork(lambda: T0)
    comp_svc = CompartmentsService(
        storage=lambda: storage, profiles=lambda: profiles, issuer=lambda: issuer, clock=lambda: T0
    )

    # 建旧租户（和一个个人影子租户，验证影子租户会被自动跳过）
    await control.create_tenant(Tenant(tenant_id="pilot-co", name="试点科技", created_at=T0.timestamp()))
    await control.create_tenant(
        Tenant(tenant_id="own_01ARZ3NDEKTSV4RRFFQ69G5FAV", name="personal", created_at=T0.timestamp())
    )

    users = [
        ("usr_admin", "张总", "tenant_admin", "own_u1", T0.timestamp()),
        ("usr_fin", "李财务", "tenant_admin" if two_admins else "tenant_member", "own_u2", T0.timestamp() + 10),
        ("usr_ops", "王运营", "tenant_member", "own_u3", T0.timestamp() + 20),
    ]
    for uid, name, role, oid_raw, ts in users:
        await identity.create_user(
            UserRecord(
                tenant_id="pilot-co",
                user_id=uid,
                display_name=name,
                role=role,  # type: ignore[arg-type]
                status="active",
                created_at=ts,
            )
        )
        oid = OwnerId(oid_raw)
        await directory.create_owner(Owner(oid, "active", T0, kind="person"), None)
        await directory.link_legacy(LegacyLink(oid, "pilot-co", uid), T0)
        profiles.set(oid_raw, display_name=name, kind="person")
        fed.add_owner(oid_raw, "person", name)

    # 写入 2 个部门、2 个岗位、任职、1 条审批策略、1 个共享事项、1 条在途交接
    ts = T0.timestamp()
    async with control.coordination_store.transaction(
        "pilot-co", participants=("usr_admin", "usr_fin", "usr_ops")
    ) as tx:
        tx.organization.units["unit_fin"] = OrgUnit(
            tenant_id="pilot-co", id="unit_fin", name="财务部", created_at=ts, updated_at=ts
        )
        tx.organization.units["unit_ops"] = OrgUnit(
            tenant_id="pilot-co", id="unit_ops", name="运营部", created_at=ts, updated_at=ts
        )
        tx.organization.positions["pos_fin_lead"] = Position(
            tenant_id="pilot-co", id="pos_fin_lead", unit_id="unit_fin", name="财务主管",
            created_at=ts, updated_at=ts,
        )
        tx.organization.positions["pos_ops_lead"] = Position(
            tenant_id="pilot-co", id="pos_ops_lead", unit_id="unit_ops", name="运营经理",
            created_at=ts, updated_at=ts,
        )
        tx.organization.memberships["mem_fin"] = Membership(
            tenant_id="pilot-co", id="mem_fin", user_id="usr_fin", unit_id="unit_fin",
            position_id="pos_fin_lead", valid_from=ts, created_at=ts, updated_at=ts,
        )
        tx.organization.memberships["mem_ops"] = Membership(
            tenant_id="pilot-co", id="mem_ops", user_id="usr_ops", unit_id="unit_ops",
            position_id="pos_ops_lead", valid_from=ts, created_at=ts, updated_at=ts,
        )
        tx.collaboration.policies["apl_reimburse"] = ApprovalPolicy(
            tenant_id="pilot-co",
            id="apl_reimburse",
            name="费用报销审批",
            revisions=(
                PolicyRevision(
                    version=1,
                    name="费用报销审批",
                    steps=(FrozenSelector(selector="user", user_id="usr_fin", user_epoch=1),),
                ),
            ),
            created_at=ts,
            updated_at=ts,
        )
        tx.shared.matters["sm_q4"] = SharedMatter(
            tenant_id="pilot-co", id="sm_q4", title="四季度预算协同", owner_id="usr_admin",
            created_at=ts, updated_at=ts,
        )
        tx.shared.grants["sg_1"] = SharedAccessGrant(
            tenant_id="pilot-co", id="sg_1", matter_id="sm_q4", subject_kind="user",
            subject_id="usr_admin", subject_epoch=1, scope="full", created_at=ts, updated_at=ts,
        )
        tx.shared.members["smm_1"] = SharedMember(
            tenant_id="pilot-co", id="smm_1", matter_id="sm_q4", subject_kind="user",
            subject_id="usr_admin", role="owner", grant_id="sg_1", created_at=ts, updated_at=ts,
        )
        tx.collaboration.handoffs["hnd_1"] = Handoff(
            tenant_id="pilot-co",
            id="hnd_1",
            shared_id="sm_q4",
            requester_id="usr_admin",
            requester_epoch=1,
            target_kind="user",
            target_id="usr_ops",
            target_epoch=1,
            title="年度供应商对账交接",
            summary="请核对年度供应商对账单",
            source_access_epoch=1,
            source_grant_id="sg_1",
            source_grant_epoch=1,
            input_digest="a" * 64,
            assignee_id="usr_ops",
            assignee_epoch=1,
            status="accepted",
            created_at=ts,
            updated_at=ts,
        )

    async def on_org_created(org_id: OwnerId, display_name: str) -> None:
        """测试里把新建组织登记进假互联网络。"""
        fed.add_owner(str(org_id), "organization", display_name)

    migrator = TenantToOrgMigrator(
        control=control,
        identity=identity,
        directory=directory,
        storage=storage,
        issuer=issuer,
        org_api=org_api,
        federation=fed,
        compartments=comp_svc,
        clock=lambda: T0,
        on_org_created=on_org_created,
    )
    return migrator, directory, org_api, fed, comp_svc, issuer


async def test_pilot_tenant_idempotent_migration_and_reconcile() -> None:
    """验收 #6：旧租户无损迁成组织玄圃，对账 diff_count==0，重跑第二次 100% 幂等。"""
    migrator, directory, org_api, fed, comp_svc, issuer = await _seed_pilot_fixture()

    # 第一次迁移
    report1 = await migrator.migrate(tenant_id="pilot-co")
    assert report1.ok is True
    assert report1.total_diff == 0
    assert len(report1.tenants) == 1
    t1 = report1.tenants[0]
    assert t1.diff_count == 0
    assert t1.org_owner_id is not None
    assert t1.admin_owner_id == "own_u1"

    org_id = OwnerId(t1.org_owner_id)
    org_owner = await directory.get_owner(org_id)
    assert org_owner is not None and org_owner.kind == "organization"

    org_scope = await issuer.system(org_id, actor_id="test")
    seats = await org_api.list_seats(org_scope)
    assert len(seats) == 3  # 2 岗位 + 1 审批策略
    assert any(s.is_approver and "费用报销审批" in s.name for s in seats)

    bindings = await fed.list_bindings(org_scope, state="active")
    assert len(bindings) == 3  # 3 位员工全部建立活跃互联绑定

    for uid in ("own_u1", "own_u2", "own_u3"):
        user_scope = await issuer.owner(OwnerId(uid))
        comps = await comp_svc.list_compartments(user_scope)
        assert len(comps) == 1 and comps[0].org_owner_id == org_id

    assignments = await org_api.assignments(org_scope)
    assert len(assignments) == 2  # 1 共享事项 + 1 在途交接

    # 第二次重跑：100% 幂等，不重复建组织/席位/绑定/交办
    report2 = await migrator.migrate(tenant_id="pilot-co")
    assert report2.ok is True and report2.total_diff == 0
    assert report2.tenants[0].org_owner_id == t1.org_owner_id
    assert report2.tenants[0].already_migrated is True
    assert len(await org_api.list_seats(org_scope)) == 3
    assert len(await fed.list_bindings(org_scope, state="active")) == 3
    assert len(await org_api.assignments(org_scope)) == 2


async def test_multiple_admins_requires_explicit_selection() -> None:
    """多位活跃管理员：--dry-run 列出候选，不传 --admin-user 拒执行，显式指定则通过。"""
    migrator, _, _, _, _, _ = await _seed_pilot_fixture(two_admins=True)

    dry = await migrator.migrate(tenant_id="pilot-co", dry_run=True)
    assert dry.ok is False
    assert dry.tenants[0].requires_admin_choice is True
    assert {c["user_id"] for c in dry.tenants[0].admin_candidates} == {"usr_admin", "usr_fin"}

    with pytest.raises(InvalidRequestError, match="--admin-user"):
        await migrator.migrate(tenant_id="pilot-co", dry_run=False)

    applied = await migrator.migrate(tenant_id="pilot-co", admin_user_id="usr_fin")
    assert applied.ok is True
    assert applied.tenants[0].admin_owner_id == "own_u2"


def test_cli_migrate_orgs_subcommand_discovered() -> None:
    """``xuanpu migrate-orgs`` 经自动发现注册，全部选项解析正常。"""
    parser = build_parser()
    ns = parser.parse_args([
        "migrate-orgs",
        "--config", "xuanpu.yaml",
        "--tenant", "pilot-co",
        "--admin-user", "usr_admin",
        "--dry-run",
        "--report", "/tmp/report.json",
    ])
    assert ns.command == "migrate-orgs"
    assert ns.config == "xuanpu.yaml"
    assert ns.tenant == "pilot-co"
    assert ns.admin_user == "usr_admin"
    assert ns.dry_run is True
    assert ns.report == "/tmp/report.json"
