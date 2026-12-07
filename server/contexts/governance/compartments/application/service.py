"""隔间应用服务：同时实现 ``CompartmentsApi`` 与 ``CompartmentAccess``（O3）。

职责：
1. 开隔间（仅个人主人）：核验主人类型、持久化 ``governance.compartment``、同事务发出
   ``governance.CompartmentOpened``；
2. 列隔间：按开启时间先后列出（默认仅活跃，可含已退出）；
3. 退出隔间：先在同一事务置 ``exited`` 并发出 ``governance.CompartmentExited``，再按登记顺序
   调用全部 ``CompartmentCleaner.purge_org_cache``，全部成功后写回 ``cache_purged_at``；任一清理
   钩子抛错原样上抛（不吞错），隔间已关闭且可重试清理；
4. 准入核验（``CompartmentAccess.can_enter`` 与 ``can_enter_scope``）：
   - 私人隔间恒允许读写；
   - 本主人名下活跃组织隔间允许读写；
   - 不存在或属于别的主人的组织隔间读写一律拒绝；
   - 已退出隔间：写操作（``write=True``）恒拒绝；管家/系统/匠人读写一律拒绝；主人本人读操作
     （``write=False``）允许进入以便在「更多」只读查看自己的个人笔记（组织缓存已清零且不可读）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.governance.compartments.adapters.documents import CompartmentDocuments
from server.contexts.governance.compartments.domain.model import (
    check_can_exit,
    check_can_open,
    validate_open_input,
)
from server.contexts.governance.compartments_api import CompartmentKind, CompartmentRecord
from server.contexts.governance.events import CompartmentExited, CompartmentOpened
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import OWNER_LABEL, Compartment, OwnerId, OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.governance.compartments_api import CompartmentCleaner
    from server.kernel.federation.ports import BindingId
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

_ACCESS_ACTOR = "governance.compartments"


class CompartmentsService:
    """``CompartmentsApi`` 与 ``CompartmentAccess`` 的真实现。"""

    def __init__(
        self,
        *,
        storage: Callable[[], Storage],
        profiles: Callable[[], OwnerProfiles],
        issuer: Callable[[], ScopeIssuer],
        clock: Callable[[], datetime],
        cleaners: Callable[[], Sequence[CompartmentCleaner]] = lambda: (),
    ) -> None:
        """注入存储、主人资料、作用域签发器、时钟与清理钩子列表（均延迟取）。"""
        self._storage = storage
        self._profiles = profiles
        self._issuer = issuer
        self._clock = clock
        self._cleaners = cleaners
        self._docs = CompartmentDocuments()

    async def open_compartment(
        self,
        scope: Scope,
        *,
        realm_id: str,
        display_name: str,
        kind: CompartmentKind,
        binding_id: BindingId | None = None,
        org_owner_id: OwnerId | None = None,
    ) -> CompartmentRecord:
        """在个人主人名下开启一个组织/外部企业账号隔间。"""
        profile = await self._profiles().profile(scope)
        if profile.kind != "person":
            raise InvalidRequestError("组织玄圃只有私人隔间，不能开组织隔间")
        rid, name = validate_open_input(realm_id, display_name)
        storage = self._storage()
        async with storage.unit_of_work(scope) as uow:
            found = await self._docs.get(uow.documents, scope, rid)
            existing = None if found is None else found[0]
            version = None if found is None else found[1]
            check_can_open(existing, rid)
            record = CompartmentRecord(
                compartment=Compartment("realm", rid),
                display_name=name,
                kind=kind,
                binding_id=binding_id,
                org_owner_id=org_owner_id,
                state="active",
                opened_at=self._clock(),
            )
            await self._docs.put(uow, scope, record, expected_version=version)
            uow.events.append(
                "governance.CompartmentOpened",
                CompartmentOpened(realm_id=rid, display_name=name).model_dump(mode="json"),
                label=OWNER_LABEL,
            )
        return record

    async def list_compartments(
        self,
        scope: Scope,
        *,
        include_exited: bool = False,
    ) -> list[CompartmentRecord]:
        """列出本主人名下的组织隔间，按开启先后排序。"""
        records = await self._docs.list_all(self._storage().documents, scope)
        if include_exited:
            return records
        return [r for r in records if r.state == "active"]

    async def get_compartment(
        self,
        scope: Scope,
        realm_id: str,
    ) -> CompartmentRecord | None:
        """按 ``realm_id`` 读取本主人的一条隔间记录。"""
        found = await self._docs.get(self._storage().documents, scope, realm_id)
        return None if found is None else found[0]

    async def find_by_binding(
        self,
        scope: Scope,
        binding_id: BindingId,
    ) -> CompartmentRecord | None:
        """按互联 ``binding_id`` 查找对应隔间（优先活跃，再查已退出）。"""
        records = await self._docs.list_all(self._storage().documents, scope)
        for state in ("active", "exited"):
            for rec in records:
                if rec.binding_id == binding_id and rec.state == state:
                    return rec
        return None

    async def find_by_org(
        self,
        scope: Scope,
        org_owner_id: OwnerId,
    ) -> CompartmentRecord | None:
        """按组织主人标识查找当前活跃隔间。"""
        for rec in await self.list_compartments(scope, include_exited=False):
            if rec.org_owner_id == org_owner_id:
                return rec
        return None

    async def exit_compartment(
        self,
        scope: Scope,
        realm_id: str,
        *,
        purge_cache: bool = True,
    ) -> CompartmentRecord:
        """退出隔间：置为 ``exited`` 并发事件；按需依次执行全部清理钩子并记 ``cache_purged_at``。"""
        storage = self._storage()
        async with storage.unit_of_work(scope) as uow:
            found = await self._docs.get(uow.documents, scope, realm_id)
            record = check_can_exit(None if found is None else found[0], realm_id)
            assert found is not None
            exited = replace(record, state="exited", exited_at=self._clock())
            next_version = await self._docs.put(uow, scope, exited, expected_version=found[1])
            uow.events.append(
                "governance.CompartmentExited",
                CompartmentExited(
                    realm_id=realm_id, display_name=record.display_name
                ).model_dump(mode="json"),
                label=OWNER_LABEL,
            )
        if not purge_cache:
            return exited
        for cleaner in self._cleaners():
            await cleaner.purge_org_cache(scope, exited.compartment)
        async with storage.unit_of_work(scope) as uow:
            purged = replace(exited, cache_purged_at=self._clock())
            await self._docs.put(uow, scope, purged, expected_version=next_version)
        return purged

    async def _load_for_owner(
        self,
        owner_id: OwnerId,
        compartment: Compartment,
    ) -> CompartmentRecord | None:
        """经 ``ScopeIssuer.system`` 读某位主人的指定隔间记录；主人不可用时按不存在处理。"""
        if compartment.realm_id is None:
            return None
        try:
            sys_scope = await self._issuer().system(owner_id, actor_id=_ACCESS_ACTOR)
        except OwnerInactive:
            return None
        found = await self._docs.get(self._storage().documents, sys_scope, compartment.realm_id)
        return None if found is None else found[0]

    async def is_active_compartment(
        self,
        owner_id: OwnerId,
        compartment: Compartment,
    ) -> bool:
        """私人隔间恒为真；组织隔间存在且为 ``active`` 才为真。"""
        if compartment.kind == "private":
            return True
        record = await self._load_for_owner(owner_id, compartment)
        return record is not None and record.state == "active"

    async def can_enter(
        self,
        owner_id: OwnerId,
        compartment: Compartment,
        *,
        write: bool,
    ) -> bool:
        """核验主人本人经 HTTP 能否进入隔间。

        - 私人隔间：读写皆允许；
        - 活跃组织隔间：读写皆允许；
        - 不存在（或属他人）的组织隔间：读写均拒绝；
        - 已退出组织隔间：``write=True`` 恒拒；``write=False`` 允许主人本人只读查看个人笔记。
        """
        if compartment.kind == "private":
            return True
        record = await self._load_for_owner(owner_id, compartment)
        if record is None:
            return False
        if record.state == "active":
            return True
        return not write

    async def can_enter_scope(self, scope: Scope, *, write: bool) -> bool:
        """按完整作用域（含执行者种类）核验准入：已退出隔间拒绝一切非主人执行者。"""
        if scope.compartment.kind == "private":
            return True
        record = await self._load_for_owner(scope.owner_id, scope.compartment)
        if record is None:
            return False
        if record.state == "active":
            return True
        return (not write) and scope.actor.kind == "owner"


__all__ = ["CompartmentsService"]
