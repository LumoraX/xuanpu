"""真的作用域签发器：按主人目录核对主人是 ``active`` 才签发。

``erasure_scope`` 只给 ``export_runner`` 的注销流程用，**不在 ``ScopeIssuer`` 协议上**：
注销中的主人（``erasing``）不能再经正常签发拿到作用域，但清理数据要带作用域，所以单开一个口子，
并且要求主人必须正处于 ``erasing``。

第三版（W4-0 契约稿第 3.2 节）：``owner``、``system`` 可带隔间；``org_admin`` 经注入的
``OrgAdminVerifier`` 核验后签发组织管理员作用域。没注入核验端口（O2 还没接上）时谁都不是管理员。
"""

from __future__ import annotations

import logging
from collections import Counter
from typing import TYPE_CHECKING

from server.kernel.errors import InvalidRequestError
from server.kernel.owner.deferred import Deferred, resolve
from server.kernel.scope import Actor, Compartment, NotOrgAdminError, OwnerId, OwnerInactive, Scope

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.domain import Owner
    from server.kernel.scope import OrgAdminVerifier

_log = logging.getLogger(__name__)

ERASURE_ACTOR_ID = "owner.erasure"
"""注销流程的执行者 id。"""


class DirectoryScopeIssuer:
    """``ScopeIssuer`` 的真实现：主人不存在或不是 ``active`` 一律抛 ``OwnerInactive``。"""

    def __init__(self, directory: Deferred[OwnerDirectory] | OwnerDirectory, *,
                 org_admins: Deferred[OrgAdminVerifier] | OrgAdminVerifier | None = None) -> None:
        """目录与组织管理员核验端口都可以是组合根的 ``Deferred``（用时才取）或现成的对象。

        ``org_admins`` 不给时 ``org_admin`` 一律抛 ``NotOrgAdminError``（失败即拒，不假装通过）。
        """
        self._directory = directory
        self._org_admins = org_admins
        self._counts: Counter[str] = Counter()

    def _dir(self) -> OwnerDirectory:
        """取目录：``Deferred`` 就现取，否则原样。"""
        d = self._directory
        return resolve(d)

    async def _require_active(self, owner_id: OwnerId) -> Owner:
        """主人不存在或不是 active 就抛 ``OwnerInactive``；交回主人。"""
        owner = await self._dir().get_owner(owner_id)
        if owner is None or owner.status != "active":
            raise OwnerInactive(f"主人 {owner_id} 不是 active")
        return owner

    async def _compartment_for(self, owner_id: OwnerId, compartment: Compartment | None) -> Compartment:
        """核对主人 active，并定下隔间：缺省私人；``realm`` 隔间只给个人主人。

        Raises:
            OwnerInactive: 主人不存在或不是 active。
            InvalidRequestError: 组织主人要进 ``realm`` 隔间（组织玄圃只有私人隔间）。
        """
        owner = await self._require_active(owner_id)
        chosen = compartment or Compartment.private()
        if chosen.kind == "realm" and owner.kind != "person":
            raise InvalidRequestError("组织玄圃只有私人隔间，不能进组织隔间")
        return chosen

    async def owner(self, owner_id: OwnerId, *, compartment: Compartment | None = None) -> Scope:
        """签发主人本人的作用域；``compartment`` 缺省为私人隔间。"""
        chosen = await self._compartment_for(owner_id, compartment)
        return Scope(owner_id, chosen, Actor("owner", owner_id))

    async def system(self, owner_id: OwnerId, *, actor_id: str,
                     compartment: Compartment | None = None) -> Scope:
        """签发系统作用域；按 ``actor_id`` 计数并记 DEBUG（不写内容）。

        Raises:
            ValueError: ``actor_id`` 为空。
        """
        if not actor_id:
            raise ValueError("系统作用域的 actor_id 不能为空")
        chosen = await self._compartment_for(owner_id, compartment)
        self._counts[actor_id] += 1
        _log.debug("签发系统作用域 actor=%s", actor_id)
        return Scope(owner_id, chosen, Actor("system", actor_id))

    async def org_admin(self, admin_owner_id: OwnerId, org_owner_id: OwnerId) -> Scope:
        """签发组织管理员作用域：组织的私人隔间，执行者是管理员个人（``Actor("owner", admin)``）。

        Raises:
            OwnerInactive: 管理员或组织不存在、不是 active。
            NotOrgAdminError: 管理员不是个人、目标不是组织、没注入核验端口或核验不认。
        """
        admin = await self._require_active(admin_owner_id)
        org = await self._require_active(org_owner_id)
        if admin.kind != "person" or org.kind != "organization":
            raise NotOrgAdminError("只有个人主人能以管理员身份切到组织玄圃")
        if self._org_admins is None:
            raise NotOrgAdminError("还没有接上组织管理员核验，不能切到组织")
        if not await resolve(self._org_admins).verify_admin(admin_owner_id, org_owner_id):
            raise NotOrgAdminError(f"{admin_owner_id} 不是组织 {org_owner_id} 的管理员")
        return Scope(org_owner_id, Compartment.private(), Actor("owner", str(admin_owner_id)))

    def issued_counts(self) -> Mapping[str, int]:
        """各 ``actor_id`` 已签发系统作用域的次数（快照）。"""
        return dict(self._counts)


async def erasure_scope(directory: OwnerDirectory, owner_id: OwnerId) -> Scope:
    """注销流程的作用域：主人必须正处于 ``erasing``，否则抛 ``OwnerInactive``。"""
    owner = await directory.get_owner(owner_id)
    if owner is None or owner.status != "erasing":
        raise OwnerInactive(f"主人 {owner_id} 不在注销中")
    return Scope(owner_id, Compartment.private(), Actor("system", ERASURE_ACTOR_ID))
