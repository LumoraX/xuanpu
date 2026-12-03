"""测试用的作用域夹具与假签发器。"""

from __future__ import annotations

from server.kernel.scope import Actor, Compartment, OwnerId, OwnerInactive, Scope


def scope_for(owner: str = "own_a", actor: Actor | None = None) -> Scope:
    """造私人隔间的作用域；不给执行者就是主人本人。"""
    return Scope(OwnerId(owner), Compartment.private(), actor or Actor("owner", owner))


def system_scope(owner: str, actor_id: str) -> Scope:
    """造系统执行者的作用域。"""
    return scope_for(owner, Actor("system", actor_id))


class FakeScopeIssuer:
    """内存版签发器；``inactive`` 里的主人签发时抛 ``OwnerInactive``。"""

    def __init__(self, inactive: set[str] | None = None) -> None:
        """记录不活跃的主人集合。"""
        self.inactive: set[str] = set(inactive or ())

    def _check(self, owner_id: str) -> None:
        """主人不活跃就拒绝。"""
        if owner_id in self.inactive:
            raise OwnerInactive(f"主人 {owner_id} 不是 active")

    async def owner(self, owner_id: OwnerId) -> Scope:
        """签发主人本人的作用域。"""
        self._check(owner_id)
        return scope_for(owner_id)

    async def system(self, owner_id: OwnerId, *, actor_id: str) -> Scope:
        """签发系统作用域。"""
        self._check(owner_id)
        return system_scope(owner_id, actor_id)
