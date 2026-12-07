"""作用域、标签与签发协议。

每次读写都必须带 ``Scope``（主人、隔间、执行者）；没有它就调不了任何存储。
``Scope`` 只能经 ``ScopeIssuer`` 造出（真实现归 L1），测试用 ``tests/fakes/scope.py``。
第三版（W4-0 契约稿第 3.2 节）加了隔间签发、组织管理员签发与两个核验端口
``OrgAdminVerifier``（真实现：O2）、``CompartmentAccess``（真实现：O3）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NewType, Protocol

from ulid import ULID

from server.kernel.errors import PermissionDeniedError, PlatformError

OwnerId = NewType("OwnerId", str)
"""主人 id，形如 ``own_`` 加 ULID。"""

Trust = Literal["owner", "verified", "external", "inferred"]
Sensitivity = Literal["normal", "private", "secret"]


class OwnerInactive(PlatformError):
    """主人不是 active 状态，不能签发作用域。"""

    code = "owner_inactive"
    status = 403


class NotOrgAdminError(PermissionDeniedError):
    """不是该组织玄圃的现任唯一管理员（或目标不是组织、签发人不是个人），不能切到组织。"""

    code = "not_org_admin"


class CompartmentClosedError(PermissionDeniedError):
    """指定的隔间不存在、已退出或不许这样进入（例如已退出的组织隔间禁止写入）。"""

    code = "compartment_closed"


@dataclass(frozen=True)
class Compartment:
    """隔间：主人这边的一块。私人的，或某个组织的。"""

    kind: Literal["private", "realm"]
    realm_id: str | None = None

    def __post_init__(self) -> None:
        """校验 realm_id 与 kind 一致：realm 必填，private 必空。"""
        if self.kind == "realm" and not self.realm_id:
            raise ValueError("realm 隔间必须带 realm_id")
        if self.kind == "private" and self.realm_id is not None:
            raise ValueError("private 隔间不能带 realm_id")

    @classmethod
    def private(cls) -> Compartment:
        """私人隔间。"""
        return cls(kind="private")


@dataclass(frozen=True)
class Actor:
    """谁在做：主人本人、管家、某位匠人、某个连接、系统。"""

    kind: Literal["owner", "butler", "artisan", "connection", "system"]
    id: str

    def __post_init__(self) -> None:
        """管家的 id 固定为 ``butler``。"""
        if self.kind == "butler" and self.id != "butler":
            raise ValueError("butler 的 id 必须是 'butler'")


@dataclass(frozen=True)
class Scope:
    """一次读写的作用域。"""

    owner_id: OwnerId
    compartment: Compartment
    actor: Actor

    def as_actor(self, actor: Actor) -> Scope:
        """同一主人、同一隔间，换执行者。

        不能换成主人本人：主人本人的作用域只经 ``ScopeIssuer.owner`` 或 ``require_scope`` 签发
        （签发时核对主人是 active），否则管家、匠人或系统能自己把身份抬成主人，绕过来源规则。

        Raises:
            ValueError: ``actor.kind == "owner"``。
        """
        if actor.kind == "owner":
            raise ValueError("as_actor 不能换成主人本人：主人的作用域只经 ScopeIssuer.owner 签发")
        return Scope(self.owner_id, self.compartment, actor)


@dataclass(frozen=True)
class Label:
    """跟着数据走的标签。"""

    compartment: Compartment
    trust: Trust
    sensitivity: Sensitivity = "normal"


OWNER_LABEL = Label(Compartment.private(), "owner")
EXTERNAL_LABEL = Label(Compartment.private(), "external")


def new_owner_id() -> OwnerId:
    """生成新的主人 id：``own_`` 加 ULID。"""
    return OwnerId(f"own_{ULID()}")


@dataclass(frozen=True)
class ManagedOrgSummary:
    """某位个人主人管理的一家组织玄圃（给 ``GET /v2/me`` 的 ``managed_organizations``）。"""

    org_owner_id: OwnerId
    display_name: str
    binding_id: str


class OrgAdminVerifier(Protocol):
    """核验某位个人主人是否为某组织玄圃的现任唯一管理员（真实现：O2，经 O1 签名绑定核对）。"""

    async def verify_admin(self, person_owner_id: OwnerId, org_owner_id: OwnerId) -> bool:
        """``person_owner_id`` 是 ``org_owner_id`` 的现任唯一管理员时为真。"""
        ...

    async def list_managed(self, person_owner_id: OwnerId) -> tuple[ManagedOrgSummary, ...]:
        """这位个人主人现任管理员的全部组织；一家都没有交回空元组。"""
        ...


class CompartmentAccess(Protocol):
    """核验个人主人名下某个隔间是否存在且允许进入（真实现：O3）。"""

    async def can_enter(self, owner_id: OwnerId, compartment: Compartment, *, write: bool) -> bool:
        """``write`` 为真时问能不能写入；已退出的组织隔间写入一律为假。"""
        ...


class ScopeIssuer(Protocol):
    """唯一能造 Scope 的地方。主人不是 active 时签发都抛 ``OwnerInactive``。"""

    async def owner(self, owner_id: OwnerId, *, compartment: Compartment | None = None) -> Scope:
        """签发主人本人的作用域；``compartment`` 缺省为私人隔间（与第一版逐字相同）。

        传入 ``realm`` 隔间时主人必须是个人（组织玄圃只有私人隔间）。隔间准入
        （``CompartmentAccess``）由调用方先核，签发器只核主人的状态与类型。
        """
        ...

    async def system(self, owner_id: OwnerId, *, actor_id: str,
                     compartment: Compartment | None = None) -> Scope:
        """签发系统作用域，只给内核工作者与事件处理器用，签发留痕；``compartment`` 缺省为私人隔间。"""
        ...

    async def org_admin(self, admin_owner_id: OwnerId, org_owner_id: OwnerId) -> Scope:
        """签发组织管理员作用域：``Scope(org, private, Actor("owner", admin))``。

        Raises:
            OwnerInactive: 管理员或组织不存在、不是 active。
            NotOrgAdminError: 管理员不是个人、目标不是组织，或 ``OrgAdminVerifier`` 不认。
        """
        ...
