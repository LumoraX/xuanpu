"""隔间的假实现 ``FakeCompartmentsApi``（W4-0 契约稿第 6.2 节）：按主人分开存隔间记录。

同一个对象同时满足 ``CompartmentsApi`` 与 ``server.kernel.scope.CompartmentAccess``。退出时按登记
顺序调每个 ``CompartmentCleaner``；钩子抛错原样往上抛（不吞），隔间此时已记为退出、``cache_purged_at``
不填，留给调用方重试清理。已退出的组织隔间读写一律进不去（失败即拒）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.governance.compartments_api import CompartmentRecord
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import Compartment

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.governance.compartments_api import CompartmentCleaner, CompartmentKind
    from server.kernel.federation.ports import BindingId
    from server.kernel.scope import OwnerId, Scope


class FakeCompartmentsApi:
    """内存版 ``CompartmentsApi`` 加 ``CompartmentAccess``。"""

    def __init__(self, clock: Callable[[], datetime], *,
                 cleaners: Sequence[CompartmentCleaner] = (),
                 organizations: set[str] | None = None) -> None:
        """时钟必须注入；``cleaners`` 是登记的清理钩子；``organizations`` 里的主人是组织（不能开隔间）。"""
        self._clock = clock
        self._cleaners = tuple(cleaners)
        self._organizations = set(organizations or ())
        self._records: dict[str, dict[str, CompartmentRecord]] = {}

    async def open_compartment(self, scope: Scope, *, realm_id: str, display_name: str,
                               kind: CompartmentKind, binding_id: BindingId | None = None,
                               org_owner_id: OwnerId | None = None) -> CompartmentRecord:
        """开一个组织隔间；同号已开着抛 ``ConflictError``，退出过的同号可以重开。"""
        if scope.owner_id in self._organizations:
            raise InvalidRequestError("组织玄圃只有私人隔间，不能开组织隔间")
        if not realm_id.strip() or not display_name.strip():
            raise InvalidRequestError("隔间号与名字都不能为空")
        mine = self._records.setdefault(scope.owner_id, {})
        old = mine.get(realm_id)
        if old is not None and old.state == "active":
            raise ConflictError(f"隔间 {realm_id} 已经开着")
        record = CompartmentRecord(Compartment("realm", realm_id), display_name, kind,
                                   binding_id, org_owner_id, "active", self._clock())
        mine.pop(realm_id, None)
        mine[realm_id] = record
        return record

    async def list_compartments(self, scope: Scope, *,
                                include_exited: bool = False) -> list[CompartmentRecord]:
        """按开的先后。"""
        items = self._records.get(scope.owner_id, {}).values()
        return [r for r in items if include_exited or r.state == "active"]

    async def exit_compartment(self, scope: Scope, realm_id: str, *,
                               purge_cache: bool = True) -> CompartmentRecord:
        """记为退出，再按需调清理钩子。"""
        mine = self._records.get(scope.owner_id, {})
        record = mine.get(realm_id)
        if record is None:
            raise NotFoundError(f"隔间 {realm_id} 不存在")
        if record.state == "exited":
            raise ConflictError(f"隔间 {realm_id} 已经退出")
        exited = replace(record, state="exited", exited_at=self._clock())
        mine[realm_id] = exited
        if not purge_cache:
            return exited
        for cleaner in self._cleaners:
            await cleaner.purge_org_cache(scope, exited.compartment)
        purged = replace(exited, cache_purged_at=self._clock())
        mine[realm_id] = purged
        return purged

    async def is_active_compartment(self, owner_id: OwnerId, compartment: Compartment) -> bool:
        """私人隔间恒真；组织隔间开着才真。"""
        if compartment.kind == "private":
            return True
        record = self._records.get(owner_id, {}).get(str(compartment.realm_id))
        return record is not None and record.state == "active"

    async def can_enter(self, owner_id: OwnerId, compartment: Compartment, *, write: bool) -> bool:
        """开着的隔间能读能写；已退出、没有的组织隔间读写都不行。"""
        return await self.is_active_compartment(owner_id, compartment)
