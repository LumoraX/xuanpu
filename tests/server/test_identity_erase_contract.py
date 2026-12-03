"""身份存储 ``erase_user_identities`` 的契约：内存实现与 Postgres 实现各跑一遍。

单独成文件：``test_identity_store_contract.py`` 已经很长。迁来的主人注销时，旧员工的外部身份
（飞书等绑定）要一条不剩（路线图第 1 节第 5 条）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.owner.identity import ExternalIdentity, UserRecord
from server.kernel.owner.tenancy import Tenant

if TYPE_CHECKING:
    from server.kernel.owner.identity import IdentityStore
    from server.kernel.storage.controlplane import ControlPlaneStore


async def test_erase_user_identities_removes_only_that_user(
    identity_stores: tuple[ControlPlaneStore, IdentityStore],
) -> None:
    """删掉一名员工在各身份源的外部身份，返回条数；同租户别人与别的租户同名员工不受牵连；重做返回 0。"""
    control, identity = identity_stores
    for tenant_id in ("acme", "other"):
        await control.create_tenant(Tenant(tenant_id=tenant_id, name=tenant_id, created_at=1.0))
        for user_id in ("usr_a", "usr_b"):
            await identity.create_user(UserRecord(tenant_id=tenant_id, user_id=user_id,
                                                  display_name=user_id, created_at=1.0))
            await identity.create_external_identity(ExternalIdentity(
                tenant_id, "feishu", f"on_{user_id}", user_id, {"open_id": "ou"}))
    await identity.create_external_identity(
        ExternalIdentity("acme", "wecom", "wx_usr_a", "usr_a", {}))

    assert await identity.erase_user_identities("acme", "usr_a") == 2
    assert await identity.get_user_by_identity("acme", "feishu", "on_usr_a") is None
    assert await identity.get_user_by_identity("acme", "wecom", "wx_usr_a") is None
    assert await identity.list_external_identities("acme", "feishu", user_id="usr_a") == []
    for tenant_id, user_id in (("acme", "usr_b"), ("other", "usr_a"), ("other", "usr_b")):
        kept = await identity.get_user_by_identity(tenant_id, "feishu", f"on_{user_id}")
        assert kept is not None and kept.user_id == user_id
    # 员工行本身留着（停用与洗名由调用方做），身份可以重新绑
    assert await identity.get_user("acme", "usr_a") is not None
    assert await identity.erase_user_identities("acme", "usr_a") == 0
    assert await identity.erase_user_identities("acme", "usr_missing") == 0
    await identity.create_external_identity(
        ExternalIdentity("acme", "feishu", "on_usr_a", "usr_a", {}))
