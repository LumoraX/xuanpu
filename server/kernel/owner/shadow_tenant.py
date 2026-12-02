"""影子租户：每位主人在旧控制面里有一行 ``Tenant(tenant_id=owner_id, name="personal")``。

理由见设计稿第 5.4 节：密钥表对租户表有外键，L5、L10 按 ``tenant_id=owner_id`` 存密钥。
删除严格按 W0b §7.5 的三步：控制面租户数据 → 身份存储 → 控制面租户行。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.owner.tenancy import Tenant

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import OwnerId
    from server.kernel.storage.controlplane.store import ControlPlaneStore

SHADOW_TENANT_NAME = "personal"
"""影子租户的名字。"""


async def create_shadow_tenant(control: ControlPlaneStore, owner_id: OwnerId, *,
                               now: datetime) -> None:
    """建主人的影子租户；同 id 的租户已存在时控制面抛 ``ConflictError``。"""
    await control.create_tenant(
        Tenant(tenant_id=owner_id, name=SHADOW_TENANT_NAME, created_at=now.timestamp()))


async def erase_shadow_tenant(control: ControlPlaneStore, identity: IdentityStore,
                              owner_id: OwnerId) -> None:
    """按三步顺序删影子租户；任何一步失败原样抛出，已删的不回滚，重试从头再来即可（每步幂等）。"""
    await control.erase_tenant_data(owner_id)
    await identity.erase_tenant(owner_id)
    await control.erase_tenant(owner_id)


__all__ = ["SHADOW_TENANT_NAME", "create_shadow_tenant", "erase_shadow_tenant"]
