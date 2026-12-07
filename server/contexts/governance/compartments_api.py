"""个人主人名下的隔间与退出清理（W4-0 契约稿第 6.2 节，冻结；真实现：O3）。

一个组织隔间是 ``Compartment("realm", realm_id)``：加入组织（或接上外部企业账号）时开，退出时关，
关的时候调各上下文登记的 ``CompartmentCleaner`` 清掉这块的工作缓存与组织引用，本人笔记留着。
同一个实现还满足 ``server.kernel.scope.CompartmentAccess``（``require_scope`` 核隔间准入用）。
假实现是 ``tests/fakes/compartments.py::FakeCompartmentsApi``，契约在
``tests/contracts/compartments_suite.py``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.federation.ports import BindingId
    from server.kernel.scope import Compartment, OwnerId, Scope

CompartmentKind = Literal["organization", "enterprise_account"]
"""隔间对着什么：一家组织玄圃，或一个外部企业账号。"""


@dataclass(frozen=True)
class CompartmentRecord:
    """主人名下的一个组织隔间。"""

    compartment: Compartment
    """``Compartment("realm", realm_id)``。"""
    display_name: str
    """组织名或外部企业名。"""
    kind: CompartmentKind
    binding_id: BindingId | None
    org_owner_id: OwnerId | None
    state: Literal["active", "exited"]
    opened_at: datetime
    exited_at: datetime | None = None
    cache_purged_at: datetime | None = None


class CompartmentCleaner(Protocol):
    """各上下文经 ``composer.extend(CompartmentCleaner, ...)`` 登记：退出组织时清掉该隔间的工作缓存与
    组织引用，保留本人笔记。"""

    async def purge_org_cache(self, scope: Scope, compartment: Compartment) -> int:
        """清掉 ``compartment`` 里本上下文的工作缓存，交回清掉的条数。"""
        ...


class CompartmentsApi(Protocol):
    """个人主人名下的组织隔间。"""

    async def open_compartment(self, scope: Scope, *, realm_id: str, display_name: str,
                               kind: CompartmentKind,
                               binding_id: BindingId | None = None,
                               org_owner_id: OwnerId | None = None) -> CompartmentRecord:
        """开一个组织隔间。

        Raises:
            InvalidRequestError: 主人不是个人，或 ``realm_id``、``display_name`` 为空。
            ConflictError: 同一个 ``realm_id`` 已经开着。
        """
        ...

    async def list_compartments(self, scope: Scope, *,
                                include_exited: bool = False) -> list[CompartmentRecord]:
        """主人名下的组织隔间，按开的先后；缺省不含已退出的。"""
        ...

    async def exit_compartment(self, scope: Scope, realm_id: str, *,
                               purge_cache: bool = True) -> CompartmentRecord:
        """退出隔间：记为 ``exited``；``purge_cache`` 为真时调全部登记的清理钩子并记 ``cache_purged_at``。

        Raises:
            NotFoundError: 没有这个隔间。
            ConflictError: 已经退出过。
        """
        ...

    async def is_active_compartment(self, owner_id: OwnerId, compartment: Compartment) -> bool:
        """这个隔间是否开着；私人隔间恒为真，已退出或没有的组织隔间为假。"""
        ...


__all__ = ["CompartmentCleaner", "CompartmentKind", "CompartmentRecord", "CompartmentsApi"]
