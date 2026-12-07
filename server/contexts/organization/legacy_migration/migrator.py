"""试点旧租户迁成组织玄圃的幂等迁移器（O3，ADR 0029 第 8 条、ADR 0032 第 16 条）。

读取旧控制面非影子租户（``not is_owner_id(tenant_id)``）：
1. 按规则确定唯一管理员（唯一活跃 ``tenant_admin`` 或显式 ``admin_user_id``；存在多位活跃管理员时在
   ``dry_run`` 列出候选并要求显式指定，符合 ADR 0032 第 16 条）；
2. 为租户建立组织主人（``Owner(kind="organization")``）与组织档案，记录进幂等账本
   ``organization.migration_ledger``；
3. 为该租户下在 ``xp_owner_legacy_links`` 已回填的每位活跃个人主人建立签名互联绑定
   （``MembershipBinding``）并开启对应组织隔间；
4. 将旧部门、岗位与审批策略映射为 ``Seat``（审批策略映射为 ``is_approver=True`` 席位），将旧共享事项
   与在途交接映射为组织初始交办；
5. 产出前后计数与摘要对账报告，``diff_count == 0`` 才标记完成；重跑 100% 幂等，不重复建组织、席位、
   绑定、隔间或交办。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from server.contexts.organization.api import Seat
from server.contexts.organization.legacy_migration.reconcile import (
    MigrationReport,
    ReconciliationItem,
    TenantMigrationResult,
    digest_ids,
)
from server.contexts.organization.legacy_migration.snapshot import (
    extract_coordination_snapshot,
    stable_seat_id,
)
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.owner.identity.models import UserQuery, UserRecord
from server.kernel.owner.tenancy import is_owner_id
from server.kernel.scope import OWNER_LABEL, OwnerId

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.contexts.governance.compartments_api import CompartmentsApi
    from server.contexts.organization.api import OrganizationApi
    from server.kernel.federation.ports import BindingId, MembershipBinding, MembershipRegistry
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.storage.ports import Storage

LEDGER_COLLECTION = "organization.migration_ledger"
"""旧租户迁组织玄圃的幂等账本集合（W4-0 契约稿第 10.3 节）。"""

_MIGRATOR_ACTOR = "organization.legacy_migration"
_DEFAULT_SLA_HOURS = 24


@dataclass(frozen=True)
class _LegacySnapshot:
    """单个旧租户待迁移的结构化快照。"""

    users: tuple[UserRecord, ...]
    linked_owners: dict[str, OwnerId]
    seat_specs: tuple[dict[str, Any], ...]
    work_items: tuple[dict[str, Any], ...]


class TenantToOrgMigrator:
    """试点旧租户 → 组织玄圃幂等迁移器。"""

    def __init__(
        self,
        *,
        control: ControlPlaneStore,
        identity: IdentityStore,
        directory: OwnerDirectory,
        storage: Storage,
        issuer: ScopeIssuer,
        org_api: OrganizationApi,
        federation: MembershipRegistry,
        compartments: CompartmentsApi,
        clock: Callable[[], datetime],
        locale: str = "zh-CN",
        timezone: str = "Asia/Shanghai",
        on_org_created: Callable[[OwnerId, str], Awaitable[None]] | None = None,
    ) -> None:
        """注入控制面、身份、主人目录、存储、作用域签发器、组织/互联/隔间端口与时钟。"""
        self._control = control
        self._identity = identity
        self._directory = directory
        self._storage = storage
        self._issuer = issuer
        self._org_api = org_api
        self._federation = federation
        self._compartments = compartments
        self._clock = clock
        self._locale = locale
        self._timezone = timezone
        self._on_org_created = on_org_created

    async def migrate(
        self,
        *,
        tenant_id: str | None = None,
        admin_user_id: str | None = None,
        dry_run: bool = False,
    ) -> MigrationReport:
        """执行全量或指定租户的迁移（或试运行对账）。"""
        tenants = [t for t in await self._control.list_tenants() if not is_owner_id(t.tenant_id)]
        if tenant_id is not None:
            tenants = [t for t in tenants if t.tenant_id == tenant_id]
            if not tenants:
                raise NotFoundError(f"旧租户 {tenant_id} 不存在（或它是个人影子租户）")
        results: list[TenantMigrationResult] = []
        for tenant in tenants:
            results.append(
                await self._migrate_one(
                    tenant.tenant_id,
                    tenant.name,
                    admin_user_id=admin_user_id,
                    dry_run=dry_run,
                )
            )
        return MigrationReport(
            mode="dry_run" if dry_run else "apply",
            generated_at=self._clock(),
            tenants=tuple(results),
        )

    async def _all_users(self, tenant_id: str) -> list[UserRecord]:
        """翻页读出一个旧租户的全部员工。"""
        out: list[UserRecord] = []
        after: str | None = None
        while True:
            page = await self._identity.list_users(tenant_id, UserQuery(after=after, limit=100))
            out.extend(page)
            if len(page) < 100:
                return out
            after = page[-1].user_id

    async def _pick_admin(
        self,
        users: list[UserRecord],
        linked: dict[str, OwnerId],
        explicit_user_id: str | None,
    ) -> tuple[UserRecord | None, tuple[dict[str, str], ...], bool]:
        """选出唯一组织管理员；多位活跃管理员且未显式指定时返回候选清单。"""
        active_users = [u for u in users if u.status == "active" and u.user_id in linked]
        active_admins = sorted(
            (u for u in active_users if u.role == "tenant_admin"),
            key=lambda u: (u.created_at, u.user_id),
        )
        candidates = tuple(
            {
                "user_id": u.user_id,
                "display_name": u.display_name,
                "owner_id": str(linked[u.user_id]),
            }
            for u in active_admins
        )
        if explicit_user_id is not None:
            chosen = next((u for u in active_users if u.user_id == explicit_user_id), None)
            if chosen is None:
                raise InvalidRequestError(
                    f"指定的管理员 {explicit_user_id} 不存在、已停用或尚未回填个人玄圃"
                )
            return chosen, candidates, False
        if len(active_admins) > 1:
            return None, candidates, True
        if len(active_admins) == 1:
            return active_admins[0], candidates, False
        fallback = sorted(active_users, key=lambda u: (u.created_at, u.user_id))
        return (fallback[0] if fallback else None), candidates, False

    async def _snapshot(self, tenant_id: str) -> _LegacySnapshot:
        """读取旧租户的员工对应、部门/岗位、审批策略、共享事项与在途交接快照。"""
        users = await self._all_users(tenant_id)
        linked: dict[str, OwnerId] = {}
        for user in users:
            link = await self._directory.legacy_link(tenant_id, user.user_id)
            if link is not None:
                owner = await self._directory.get_owner(link.owner_id)
                if owner is not None and owner.status == "active":
                    linked[user.user_id] = link.owner_id
        seat_specs, work_items = await self._read_coordination(tenant_id)
        return _LegacySnapshot(
            users=tuple(users),
            linked_owners=linked,
            seat_specs=tuple(seat_specs),
            work_items=tuple(work_items),
        )

    async def _read_coordination(
        self,
        tenant_id: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """从旧协调存储只读提取部门/岗位/审批策略与共享事项/在途交接。"""
        async with self._control.coordination_store.transaction(tenant_id) as tx:
            return extract_coordination_snapshot(tenant_id, tx)

    async def _load_ledger(self, admin_scope: Scope, tenant_id: str) -> dict[str, Any] | None:
        """读取指定租户的迁移幂等账本。"""
        doc = await self._storage.documents.get(
            admin_scope, LEDGER_COLLECTION, f"tenant:{tenant_id}"
        )
        return None if doc is None else dict(doc.body)

    async def _save_ledger(
        self,
        scope: Scope,
        tenant_id: str,
        body: dict[str, Any],
    ) -> None:
        """写入或更新迁移幂等账本。"""
        doc_id = f"tenant:{tenant_id}"
        async with self._storage.unit_of_work(scope) as uow:
            existing = await uow.documents.get(scope, LEDGER_COLLECTION, doc_id)
            await uow.documents.put(
                scope,
                LEDGER_COLLECTION,
                doc_id,
                body,
                label=OWNER_LABEL,
                expected_version=None if existing is None else existing.version,
            )

    async def _migrate_one(
        self,
        tenant_id: str,
        tenant_name: str,
        *,
        admin_user_id: str | None,
        dry_run: bool,
    ) -> TenantMigrationResult:
        """迁移（或试运行）单个旧租户并产出对账结果。"""
        snap = await self._snapshot(tenant_id)
        admin, candidates, needs_choice = await self._pick_admin(
            list(snap.users), snap.linked_owners, admin_user_id
        )
        warnings: list[str] = []
        unlinked = [u.user_id for u in snap.users if u.status == "active" and u.user_id not in snap.linked_owners]
        if unlinked:
            warnings.append(f"有 {len(unlinked)} 名活跃员工尚未回填个人玄圃，暂跳过互联绑定")
        if needs_choice:
            if not dry_run:
                raise InvalidRequestError(
                    f"旧租户 {tenant_id} 有多位活跃管理员，请先运行 --dry-run 核对并通过 --admin-user 显式指定唯一管理员"
                )
            return TenantMigrationResult(
                tenant_id=tenant_id,
                tenant_name=tenant_name,
                org_owner_id=None,
                admin_user_id=None,
                admin_owner_id=None,
                admin_candidates=candidates,
                requires_admin_choice=True,
                dry_run=True,
                already_migrated=False,
                items=(),
                warnings=tuple(warnings),
            )
        if admin is None:
            raise InvalidRequestError(f"旧租户 {tenant_id} 没有已回填个人玄圃的活跃员工，无法确定管理员")
        admin_owner_id = snap.linked_owners[admin.user_id]
        admin_scope = await self._issuer.owner(admin_owner_id)
        ledger = await self._load_ledger(admin_scope, tenant_id)
        already = ledger is not None and ledger.get("status") == "completed"
        member_ids = sorted(set(snap.linked_owners.values()))
        seat_ids = [str(s["seat_id"]) for s in snap.seat_specs]
        work_ids = [str(w["legacy_id"]) for w in snap.work_items]
        if dry_run:
            items = (
                ReconciliationItem("members", len(member_ids), len(member_ids),
                                   digest_ids(member_ids), digest_ids(member_ids)),
                ReconciliationItem("seats", len(seat_ids), len(seat_ids),
                                   digest_ids(seat_ids), digest_ids(seat_ids)),
                ReconciliationItem("work_items", len(work_ids), len(work_ids),
                                   digest_ids(work_ids), digest_ids(work_ids)),
            )
            return TenantMigrationResult(
                tenant_id=tenant_id,
                tenant_name=tenant_name,
                org_owner_id=None if ledger is None else str(ledger["org_owner_id"]),
                admin_user_id=admin.user_id,
                admin_owner_id=str(admin_owner_id),
                admin_candidates=candidates,
                requires_admin_choice=False,
                dry_run=True,
                already_migrated=already,
                items=items,
                warnings=tuple(warnings),
            )
        return await self._apply_one(
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            snap=snap,
            admin=admin,
            admin_owner_id=admin_owner_id,
            admin_scope=admin_scope,
            candidates=candidates,
            ledger=ledger,
            warnings=tuple(warnings),
        )

    async def _ensure_org(
        self,
        admin_scope: Scope,
        tenant_name: str,
        ledger: dict[str, Any] | None,
    ) -> tuple[OwnerId, bool]:
        """确保组织玄圃已创建（幂等复用账本里的 ``org_owner_id``）。"""
        if ledger is not None and ledger.get("org_owner_id"):
            return OwnerId(str(ledger["org_owner_id"])), True
        org_owner_id = await self._org_api.create_organization(
            admin_scope,
            display_name=tenant_name,
            locale=self._locale,
            timezone=self._timezone,
        )
        if await self._directory.get_owner(org_owner_id) is None:
            try:
                await self._directory.create_organization(org_owner_id, now=self._clock())
            except ConflictError:
                pass
        if self._on_org_created is not None:
            await self._on_org_created(org_owner_id, tenant_name)
        return org_owner_id, False

    async def _ensure_bindings_and_compartments(
        self,
        org_scope: Scope,
        org_owner_id: OwnerId,
        tenant_name: str,
        admin_owner_id: OwnerId,
        member_owner_ids: list[OwnerId],
    ) -> dict[OwnerId, MembershipBinding]:
        """幂等建立管理员与全部成员的互联绑定，并在各个人主人侧开启组织隔间。"""
        existing = {
            b.member_owner_id: b
            for b in await self._federation.list_bindings(org_scope, state="active")
        }
        bindings: dict[OwnerId, MembershipBinding] = dict(existing)
        if admin_owner_id not in bindings:
            bindings[admin_owner_id] = await self._federation.create_admin_binding(
                org_scope, admin_owner_id=admin_owner_id
            )
        for member_id in member_owner_ids:
            if member_id not in bindings:
                invite = await self._federation.issue_invite(org_scope, ttl_hours=24)
                member_scope = await self._issuer.owner(member_id)
                bindings[member_id] = await self._federation.accept_invite(member_scope, invite)
        for member_id, binding in bindings.items():
            member_scope = await self._issuer.owner(member_id)
            active_comps = await self._compartments.list_compartments(
                member_scope, include_exited=False
            )
            if not any(
                c.binding_id == binding.binding_id or c.org_owner_id == org_owner_id
                for c in active_comps
            ):
                try:
                    await self._compartments.open_compartment(
                        member_scope,
                        realm_id=binding.compartment_id,
                        display_name=tenant_name,
                        kind="organization",
                        binding_id=binding.binding_id,
                        org_owner_id=org_owner_id,
                    )
                except ConflictError:
                    pass
        return bindings

    async def _sync_seats(
        self,
        org_scope: Scope,
        snap: _LegacySnapshot,
        bindings: dict[OwnerId, MembershipBinding],
        admin_binding_id: BindingId,
    ) -> None:
        """幂等写入由旧部门/岗位/审批策略映射出来的全部席位。"""
        for spec in snap.seat_specs:
            holder_uid = spec["holder_user_id"]
            holder_owner = snap.linked_owners.get(holder_uid) if holder_uid else None
            binding_id = (
                bindings[holder_owner].binding_id
                if holder_owner is not None and holder_owner in bindings
                else admin_binding_id
            )
            seat = Seat(
                seat_id=spec["seat_id"],
                name=str(spec["name"]),
                responsibility=str(spec["responsibility"]),
                sla_hours=_DEFAULT_SLA_HOURS,
                permissions=tuple(spec["permissions"]),
                holder_kind="member",
                member_binding_id=binding_id,
                artisan_id=None,
                is_approver=bool(spec["is_approver"]),
            )
            await self._org_api.upsert_seat(org_scope, seat)

    async def _sync_work_items(
        self,
        org_scope: Scope,
        tenant_id: str,
        snap: _LegacySnapshot,
        admin_binding_id: BindingId,
    ) -> None:
        """按 ``commission_id=legacy_id`` 幂等迁移共享事项与在途交接为组织交办。"""
        if not snap.work_items:
            return
        default_seat_id = (
            snap.seat_specs[0]["seat_id"]
            if snap.seat_specs
            else stable_seat_id(tenant_id, "default", "admin")
        )
        if not snap.seat_specs:
            await self._org_api.upsert_seat(
                org_scope,
                Seat(
                    seat_id=default_seat_id,
                    name="组织总控",
                    responsibility="承接旧租户迁移事项",
                    sla_hours=_DEFAULT_SLA_HOURS,
                    permissions=("organization.dispatch_seat",),
                    holder_kind="member",
                    member_binding_id=admin_binding_id,
                    artisan_id=None,
                    is_approver=True,
                ),
            )
        existing_assignments = await self._org_api.assignments(org_scope)
        existing_commissions = {
            a.commission_id for a in existing_assignments if a.commission_id is not None
        }
        for work in snap.work_items:
            legacy_key = str(work["legacy_id"])
            if legacy_key in existing_commissions:
                continue
            await self._org_api.dispatch_to_seat(
                org_scope,
                seat_id=default_seat_id,
                brief=str(work["brief"]),
                commission_id=legacy_key,
                due_at=None,
            )

    async def _reconcile_one(
        self,
        org_scope: Scope,
        snap: _LegacySnapshot,
        member_ids: list[OwnerId],
    ) -> tuple[ReconciliationItem, ...]:
        """逐项比对源快照与目标组织玄圃落库计数及摘要。"""
        migrated_bindings = await self._federation.list_bindings(org_scope, state="active")
        migrated_member_ids = sorted({str(b.member_owner_id) for b in migrated_bindings})
        migrated_seats = await self._org_api.list_seats(org_scope)
        expected_seat_ids = [str(s["seat_id"]) for s in snap.seat_specs]
        migrated_seat_ids = [
            str(s.seat_id) for s in migrated_seats if str(s.seat_id) in set(expected_seat_ids)
        ]
        migrated_assignments = await self._org_api.assignments(org_scope)
        expected_work_ids = [str(w["legacy_id"]) for w in snap.work_items]
        migrated_work_ids = [
            str(a.commission_id)
            for a in migrated_assignments
            if a.commission_id in set(expected_work_ids)
        ]
        return (
            ReconciliationItem(
                "members",
                len(member_ids),
                len(migrated_member_ids),
                digest_ids(str(m) for m in member_ids),
                digest_ids(migrated_member_ids),
            ),
            ReconciliationItem(
                "seats",
                len(expected_seat_ids),
                len(migrated_seat_ids),
                digest_ids(expected_seat_ids),
                digest_ids(migrated_seat_ids),
            ),
            ReconciliationItem(
                "work_items",
                len(expected_work_ids),
                len(migrated_work_ids),
                digest_ids(expected_work_ids),
                digest_ids(migrated_work_ids),
            ),
        )

    async def _apply_one(
        self,
        *,
        tenant_id: str,
        tenant_name: str,
        snap: _LegacySnapshot,
        admin: UserRecord,
        admin_owner_id: OwnerId,
        admin_scope: Scope,
        candidates: tuple[dict[str, str], ...],
        ledger: dict[str, Any] | None,
        warnings: tuple[str, ...],
    ) -> TenantMigrationResult:
        """执行真实迁移并在末尾逐项对账，差异为 0 才把账本标为 ``completed``。"""
        org_owner_id, reused = await self._ensure_org(admin_scope, tenant_name, ledger)
        org_scope = await self._issuer.system(org_owner_id, actor_id=_MIGRATOR_ACTOR)
        member_ids = sorted(set(snap.linked_owners.values()))
        bindings = await self._ensure_bindings_and_compartments(
            org_scope, org_owner_id, tenant_name, admin_owner_id, member_ids
        )
        admin_binding_id: BindingId = bindings[admin_owner_id].binding_id
        await self._sync_seats(org_scope, snap, bindings, admin_binding_id)
        await self._sync_work_items(org_scope, tenant_id, snap, admin_binding_id)
        items = await self._reconcile_one(org_scope, snap, member_ids)
        result = TenantMigrationResult(
            tenant_id=tenant_id,
            tenant_name=tenant_name,
            org_owner_id=str(org_owner_id),
            admin_user_id=admin.user_id,
            admin_owner_id=str(admin_owner_id),
            admin_candidates=candidates,
            requires_admin_choice=False,
            dry_run=False,
            already_migrated=reused and (ledger is not None and ledger.get("status") == "completed"),
            items=items,
            warnings=warnings,
        )
        ledger_body = {
            "tenant_id": tenant_id,
            "org_owner_id": str(org_owner_id),
            "admin_user_id": admin.user_id,
            "admin_owner_id": str(admin_owner_id),
            "status": "completed" if result.diff_count == 0 else "incomplete",
            "diff_count": result.diff_count,
            "updated_at": self._clock().isoformat(),
        }
        await self._save_ledger(admin_scope, tenant_id, ledger_body)
        await self._save_ledger(org_scope, tenant_id, ledger_body)
        return result


__all__ = ["LEDGER_COLLECTION", "TenantToOrgMigrator"]
