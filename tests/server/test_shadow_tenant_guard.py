"""影子租户（租户标识是主人 id）不经 /v1 管理入口：签 key、改状态、改配额都当它不存在，列表里不出现。

主人的影子租户里放着保险箱、运行时会话与租约（L1 设计 5.4）；运营方若能给它签一把
``tenant_admin`` key，就绕过了「运营方看不到主人的私人内容」（红线 2）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.errors import ConflictError, NotFoundError, PermissionDeniedError
from server.kernel.owner.tenancy import QuotaLimits, Tenant
from server.platform import ROOT_PRINCIPAL

if TYPE_CHECKING:
    from tests.server.conftest import World

SHADOW = "own_01JABCDEFGHJKMNPQRSTVWXYZ0"


async def _with_shadow(world: World) -> None:
    """控制面里放一个影子租户（主人开户时由 L1 建，这里直接写库）。"""
    await world.platform.store.create_tenant(Tenant(tenant_id=SHADOW, name=SHADOW))


async def test_root_cannot_issue_keys_into_a_shadow_tenant(world: World) -> None:
    """平台管理员给影子租户签 key：当作租户不存在（404），什么都没签出来。"""
    await _with_shadow(world)
    for role in ("tenant_admin", "tenant_member"):
        with pytest.raises(NotFoundError):
            await world.platform.issue_key(ROOT_PRINCIPAL, tenant_id=SHADOW, name="grab",
                                           role=role)


async def test_root_cannot_change_shadow_status_or_quota(world: World) -> None:
    """改影子租户的状态或配额：404，库里不变。"""
    await _with_shadow(world)
    with pytest.raises(NotFoundError):
        await world.platform.set_tenant_status(ROOT_PRINCIPAL, SHADOW, "suspended")
    with pytest.raises(NotFoundError):
        await world.platform.set_tenant_quota(ROOT_PRINCIPAL, SHADOW, QuotaLimits())
    tenant = await world.platform.store.get_tenant(SHADOW)
    assert tenant is not None and tenant.status == "active"


async def test_root_cannot_create_an_owner_shaped_tenant(world: World) -> None:
    """不能新建主人 id 形状的租户：那个名字只属于主人开户。"""
    with pytest.raises(ConflictError):
        await world.platform.create_tenant(ROOT_PRINCIPAL, tenant_id=SHADOW, name="x")


async def test_admin_tenant_list_hides_shadow_tenants(world: World) -> None:
    """GET /v1/admin/tenants 只列真租户。"""
    import httpx

    from server.api.app import create_app

    await _with_shadow(world)
    app = create_app(world.platform)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get("/v1/admin/tenants",
                                  headers={"Authorization": f"Bearer {world.root_key}"})
    assert response.status_code == 200, response.text
    ids = [t["tenant_id"] for t in response.json()["tenants"]]
    assert "acme" in ids and SHADOW not in ids


async def test_tenant_admin_cannot_grant_act_as(world: World) -> None:
    """代员工调用只能由平台运营方授予：租户管理员签带这项能力的 key 被拒，不带的照常。"""
    with pytest.raises(PermissionDeniedError, match="代员工调用只能由平台运营方授予"):
        await world.platform.issue_key(world.admin, tenant_id=None, name="grab",
                                       role="tenant_member", act_as_users=True)
    plain = await world.platform.issue_key(world.admin, tenant_id=None, name="ok",
                                           role="tenant_member")
    assert plain.record.can_act_as_user is False
    granted = await world.platform.issue_key(ROOT_PRINCIPAL, tenant_id="acme", name="svc",
                                             role="tenant_member", act_as_users=True)
    assert granted.record.can_act_as_user is True
