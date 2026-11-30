"""作用域、标签与签发协议。

每次读写都必须带 ``Scope``（主人、隔间、执行者）；没有它就调不了任何存储。
``Scope`` 只能经 ``ScopeIssuer`` 造出（真实现归 L1），测试用 ``tests/fakes/scope.py``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, NewType, Protocol

from ulid import ULID

from server.kernel.errors import PlatformError

OwnerId = NewType("OwnerId", str)
"""主人 id，形如 ``own_`` 加 ULID。"""

Trust = Literal["owner", "verified", "external", "inferred"]
Sensitivity = Literal["normal", "private", "secret"]


class OwnerInactive(PlatformError):
    """主人不是 active 状态，不能签发作用域。"""

    code = "owner_inactive"
    status = 403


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


class ScopeIssuer(Protocol):
    """唯一能造 Scope 的地方。主人不是 active 时两个方法都抛 ``OwnerInactive``。"""

    async def owner(self, owner_id: OwnerId) -> Scope:
        """签发主人本人的作用域。"""
        ...

    async def system(self, owner_id: OwnerId, *, actor_id: str) -> Scope:
        """签发系统作用域，只给内核工作者与事件处理器用，签发留痕。"""
        ...
