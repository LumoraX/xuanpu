"""测试用的作用域夹具、假签发器与第三版的两个核验端口假实现。"""

from __future__ import annotations

from server.kernel.errors import InvalidRequestError
from server.kernel.scope import (
    Actor,
    Compartment,
    ManagedOrgSummary,
    NotOrgAdminError,
    OwnerId,
    OwnerInactive,
    Scope,
)


def scope_for(owner: str = "own_a", actor: Actor | None = None) -> Scope:
    """造私人隔间的作用域；不给执行者就是主人本人。"""
    return Scope(OwnerId(owner), Compartment.private(), actor or Actor("owner", owner))


def system_scope(owner: str, actor_id: str) -> Scope:
    """造系统执行者的作用域。"""
    return scope_for(owner, Actor("system", actor_id))


class FakeOrgAdminVerifier:
    """内存版组织管理员核验：``grant`` 登记谁管哪家组织，``revoke`` 撤掉。"""

    def __init__(self) -> None:
        """空表：谁都不是管理员。"""
        self._managed: dict[str, dict[str, ManagedOrgSummary]] = {}

    def grant(self, person: str, org: str, *, display_name: str = "组织",
              binding_id: str = "bnd_fake") -> None:
        """登记 ``person`` 是组织 ``org`` 的管理员。"""
        summary = ManagedOrgSummary(OwnerId(org), display_name, binding_id)
        self._managed.setdefault(person, {})[org] = summary

    def revoke(self, person: str, org: str) -> None:
        """撤掉 ``person`` 对组织 ``org`` 的管理员身份；本来就没有时什么都不做。"""
        self._managed.get(person, {}).pop(org, None)

    async def verify_admin(self, person_owner_id: OwnerId, org_owner_id: OwnerId) -> bool:
        """登记过即为真。"""
        return org_owner_id in self._managed.get(person_owner_id, {})

    async def list_managed(self, person_owner_id: OwnerId) -> tuple[ManagedOrgSummary, ...]:
        """按登记先后交回这位主人管理的组织。"""
        return tuple(self._managed.get(person_owner_id, {}).values())


class FakeCompartmentAccess:
    """内存版隔间准入：私人隔间总能进；``open`` 的组织隔间能读能写，``close`` 后写一律为假。"""

    def __init__(self) -> None:
        """空表：除私人隔间外哪儿都进不去。"""
        self._open: set[tuple[str, Compartment]] = set()
        self._readable_after_close: set[tuple[str, Compartment]] = set()

    def open(self, owner: str, compartment: Compartment) -> None:
        """登记主人名下一个开着的隔间。"""
        self._open.add((owner, compartment))
        self._readable_after_close.discard((owner, compartment))

    def close(self, owner: str, compartment: Compartment, *, readable: bool = False) -> None:
        """退出隔间：写一律为假；``readable`` 为真时还许读（如主人自己的笔记），缺省读也不许。"""
        self._open.discard((owner, compartment))
        if readable:
            self._readable_after_close.add((owner, compartment))

    async def can_enter(self, owner_id: OwnerId, compartment: Compartment, *, write: bool) -> bool:
        """私人隔间为真；开着的组织隔间为真；退出后只在 ``readable`` 且只读时为真。"""
        if compartment.kind == "private":
            return True
        key = (str(owner_id), compartment)
        if key in self._open:
            return True
        return not write and key in self._readable_after_close


class FakeScopeIssuer:
    """内存版签发器；``inactive`` 里的主人签发时抛 ``OwnerInactive``。

    第三版：``organizations`` 里的主人是组织（只有私人隔间），``org_admins`` 核验组织管理员；
    不给 ``org_admins`` 时谁都不是管理员。
    """

    def __init__(self, inactive: set[str] | None = None, *, organizations: set[str] | None = None,
                 org_admins: FakeOrgAdminVerifier | None = None) -> None:
        """记录不活跃的主人、组织主人与组织管理员核验。"""
        self.inactive: set[str] = set(inactive or ())
        self.organizations: set[str] = set(organizations or ())
        self.org_admins = org_admins

    def _check(self, owner_id: str) -> None:
        """主人不活跃就拒绝。"""
        if owner_id in self.inactive:
            raise OwnerInactive(f"主人 {owner_id} 不是 active")

    def _compartment(self, owner_id: str, compartment: Compartment | None) -> Compartment:
        """核对主人并定下隔间：缺省私人；组织主人不能进 ``realm`` 隔间。"""
        self._check(owner_id)
        chosen = compartment or Compartment.private()
        if chosen.kind == "realm" and owner_id in self.organizations:
            raise InvalidRequestError("组织玄圃只有私人隔间，不能进组织隔间")
        return chosen

    async def owner(self, owner_id: OwnerId, *, compartment: Compartment | None = None) -> Scope:
        """签发主人本人的作用域。"""
        chosen = self._compartment(owner_id, compartment)
        return Scope(owner_id, chosen, Actor("owner", owner_id))

    async def system(self, owner_id: OwnerId, *, actor_id: str,
                     compartment: Compartment | None = None) -> Scope:
        """签发系统作用域。"""
        chosen = self._compartment(owner_id, compartment)
        return Scope(owner_id, chosen, Actor("system", actor_id))

    async def org_admin(self, admin_owner_id: OwnerId, org_owner_id: OwnerId) -> Scope:
        """签发组织管理员作用域；规则同真签发器。"""
        self._check(admin_owner_id)
        self._check(org_owner_id)
        if admin_owner_id in self.organizations or org_owner_id not in self.organizations:
            raise NotOrgAdminError("只有个人主人能以管理员身份切到组织玄圃")
        if self.org_admins is None or not await self.org_admins.verify_admin(admin_owner_id, org_owner_id):
            raise NotOrgAdminError(f"{admin_owner_id} 不是组织 {org_owner_id} 的管理员")
        return Scope(org_owner_id, Compartment.private(), Actor("owner", str(admin_owner_id)))
