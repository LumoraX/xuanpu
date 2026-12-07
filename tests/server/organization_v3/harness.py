"""O2 测试装配台 ``OrgRig``：支持内存、SQLite、Postgres 三套存储与真实 ``OwnerDirectory``。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.organization import events as _org_events  # noqa: F401 —— 登记事件类型
from server.contexts.organization.v3.application.service import OrganizationService
from server.contexts.workshop.api import (
    ArtisanInfo,
    ConsultId,
    ConsultSpec,
    ConsultStatus,
    JobId,
    JobSpec,
    JobStatus,
)
from server.kernel.federation import events as _fed_events  # noqa: F401 —— 登记事件类型
from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.domain import Owner
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import DocumentOwnerProfiles, Preferences, ProfileStore
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.scope import OwnerId
from server.kernel.storage.controlplane.memory import InMemoryControlPlane
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.commission import FakeCommission
from tests.fakes.federation import FakeFederationNetwork
from tests.fakes.notify import RecordingNotifier
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.federation.ports import (
        BindingId,
        FederationTopic,
        MembershipBinding,
        OrgInvite,
    )
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


class _AutoFederationBridge:
    """包一层 ``FakeFederationNetwork``：新创建的组织或个人主人首次走互联时自动登记节点。

    真实 O1 会直接从 ``OwnerDirectory`` / ``OwnerProfiles`` 读主人信息；假网络需要预先
    ``add_owner``，此适配层只在测试里补齐这一步，不改任何生产代码。
    """

    def __init__(self, network: FakeFederationNetwork, profiles: DocumentOwnerProfiles,
                 issuer: DirectoryScopeIssuer) -> None:
        """注入假网络、资料库与作用域签发器。"""
        self.network = network
        self._profiles = profiles
        self._issuer = issuer

    async def _ensure_node(self, owner_id: OwnerId) -> None:
        """若假网络里还没有该主人节点，从真实资料库读取并登记。"""
        if owner_id in self.network._nodes:
            return
        sys_scope = await self._issuer.system(owner_id, actor_id="test")
        prof = await self._profiles.profile(sys_scope)
        self.network.add_owner(str(owner_id), prof.kind, prof.display_name)

    async def create_admin_binding(self, org_scope: Scope, *,
                                   admin_owner_id: OwnerId) -> MembershipBinding:
        """自动登记组织与管理员节点后再建管理员绑定。"""
        await self._ensure_node(org_scope.owner_id)
        await self._ensure_node(admin_owner_id)
        return await self.network.create_admin_binding(org_scope, admin_owner_id=admin_owner_id)

    async def issue_invite(self, org_scope: Scope, *, ttl_hours: int = 72) -> OrgInvite:
        """签发组织邀请。"""
        await self._ensure_node(org_scope.owner_id)
        return await self.network.issue_invite(org_scope, ttl_hours=ttl_hours)

    async def accept_invite(self, member_scope: Scope, invite: OrgInvite) -> MembershipBinding:
        """个人主人接受邀请。"""
        await self._ensure_node(member_scope.owner_id)
        return await self.network.accept_invite(member_scope, invite)

    async def leave(self, scope: Scope, binding_id: BindingId, *,
                    reason: str = "") -> MembershipBinding:
        """退出绑定。"""
        await self._ensure_node(scope.owner_id)
        return await self.network.leave(scope, binding_id, reason=reason)

    async def get_binding(self, scope: Scope, binding_id: BindingId) -> MembershipBinding | None:
        """取单条绑定。"""
        await self._ensure_node(scope.owner_id)
        return await self.network.get_binding(scope, binding_id)

    async def list_bindings(self, scope: Scope, *,
                            state: Literal["active", "exited", "all"] = "active",
                            ) -> list[MembershipBinding]:
        """列绑定。"""
        await self._ensure_node(scope.owner_id)
        return await self.network.list_bindings(scope, state=state)

    async def send(self, scope: Scope, binding_id: BindingId, *, topic: FederationTopic,
                   payload: Mapping[str, Any], idempotency_key: str) -> str:
        """发送互联信封。"""
        await self._ensure_node(scope.owner_id)
        return await self.network.send(scope, binding_id, topic=topic, payload=payload,
                                       idempotency_key=idempotency_key)


class RecordingWorkshop:
    """测试用工坊桩：记录每次派工的作用域与规格，便于断言消耗组织工坊而非成员工坊。"""

    def __init__(self) -> None:
        """初始化派工记录列表。"""
        self.dispatched: list[tuple[Scope, JobSpec]] = []

    async def dispatch(self, scope: Scope, spec: JobSpec) -> JobId:
        """记下派工并交回递增派工号。"""
        self.dispatched.append((scope, spec))
        return JobId(f"job_{len(self.dispatched)}")

    async def status(self, scope: Scope, job_id: JobId) -> JobStatus:
        """返回排队中状态。"""
        return JobStatus(job_id, "queued", 1, (), None)

    async def cancel(self, scope: Scope, job_id: JobId) -> None:
        """空取消。"""

    async def artisans(self, scope: Scope) -> list[ArtisanInfo]:
        """空名册。"""
        return []

    async def consult(self, scope: Scope, spec: ConsultSpec) -> ConsultId:
        """测试不用会诊。"""
        raise NotImplementedError

    async def consult_status(self, scope: Scope, consult_id: ConsultId) -> ConsultStatus:
        """测试不用会诊。"""
        raise NotImplementedError


@dataclass
class OrgRig:
    """一套可独立驱动的 O2 测试环境。"""

    storage: Storage
    directory: OwnerDirectory
    profiles: DocumentOwnerProfiles
    issuer: DirectoryScopeIssuer
    network: FakeFederationNetwork
    federation: _AutoFederationBridge
    workshop: RecordingWorkshop
    notifier: RecordingNotifier
    commission: FakeCommission
    control: InMemoryControlPlane
    service: OrganizationService
    now: datetime

    async def add_person(self, owner_id: str, display_name: str = "用户") -> Scope:
        """在目录与资料库建好一位活跃个人主人，交回其主人作用域。"""
        oid = OwnerId(owner_id)
        await self.directory.create_owner(Owner(oid, "active", self.now, kind="person"), None)
        s = scope_for(owner_id)
        store = ProfileStore(self.storage)
        async with self.storage.unit_of_work(s) as uow:
            await store.create(
                uow, s,
                OwnerProfile(oid, display_name, f"{owner_id}@example.com", "zh-CN",
                             "Asia/Shanghai", kind="person"),
                Preferences(),
            )
        return s

    async def join_member(self, org_scope: Scope, member_scope: Scope) -> MembershipBinding:
        """由组织签邀请、成员接受，建成真实签名互联绑定。"""
        invite = await self.federation.issue_invite(org_scope)
        return await self.federation.accept_invite(member_scope, invite)


def build_rig(
    *,
    storage: Storage | None = None,
    directory: OwnerDirectory | None = None,
    with_outbox: bool = True,
    with_control: bool = True,
    clock: Callable[[], datetime] | None = None,
) -> OrgRig:
    """在指定存储与主人目录上构造 ``OrgRig``。"""
    now = T0
    clk = clock or (lambda: now)
    st: Storage = storage if storage is not None else MemoryStorage(clock=clk)
    dir_impl: OwnerDirectory = directory if directory is not None else MemoryOwnerDirectory()
    profiles = DocumentOwnerProfiles(st)
    network = FakeFederationNetwork(clk)
    control = InMemoryControlPlane()
    workshop = RecordingWorkshop()
    notifier = RecordingNotifier(clock=FakeClock(now), profiles=profiles)
    commission = FakeCommission(clock=clk)

    # 先造签发器，service 创建后再挂进 org_admins（真实组织管理员核验）
    holder: dict[str, OrganizationService] = {}

    class _LateAdminVerifier:
        """延迟指向 ``holder['service']`` 的核验器。"""

        async def verify_admin(self, person_owner_id: OwnerId, org_owner_id: OwnerId) -> bool:
            """委派到真服务。"""
            return await holder["service"].verify_admin(person_owner_id, org_owner_id)

        async def list_managed(self, person_owner_id: OwnerId) -> Any:
            """委派到真服务。"""
            return await holder["service"].list_managed(person_owner_id)

    issuer = DirectoryScopeIssuer(dir_impl, org_admins=_LateAdminVerifier())
    federation = _AutoFederationBridge(network, profiles, issuer)
    service = OrganizationService(
        storage=lambda: st,
        directory=lambda: dir_impl,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        membership=lambda: federation,
        outbox=(lambda: federation) if with_outbox else (lambda: None),
        workshop=lambda: workshop,
        notifier=lambda: notifier,
        commission=lambda: commission,
        control=(lambda: control) if with_control else (lambda: None),
        clock=clk,
    )
    holder["service"] = service
    return OrgRig(
        storage=st,
        directory=dir_impl,
        profiles=profiles,
        issuer=issuer,
        network=network,
        federation=federation,
        workshop=workshop,
        notifier=notifier,
        commission=commission,
        control=control,
        service=service,
        now=now,
    )
