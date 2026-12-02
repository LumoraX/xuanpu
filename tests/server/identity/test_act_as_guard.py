"""代员工调用的防冒充：被代出来的调用者有标记、每次使用都留痕，租户管理员不能自授代调用能力。

第三条用例复现冒充漏洞；修复在 ``server/platform.py::issue_key``（不归 L1），走契约变更请求 1，
合并时落地后去掉 ``xfail`` 标记。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.errors import PermissionDeniedError
from server.kernel.owner.identity import new_user_id
from server.kernel.owner.identity.service import IdentityService
from server.kernel.owner.tenancy import Principal, system_principal
from server.kernel.storage.controlplane.models import AuditRecord

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


@pytest.fixture
async def ident(identity_world: Any) -> AsyncIterator[Any]:
    """配了 ``public_url`` 的平台：租户 acme，一把管理员 key、一把成员 key。"""
    async with identity_world() as item:
        yield item


def _bearer(key: str) -> dict[str, str]:
    """带 API key 的请求头。"""
    return {"Authorization": f"Bearer {key}"}


async def test_act_as_is_audited(ident: Any) -> None:
    """根凭据授予的 key 代员工调用成功：审计多一条 ``act_as_used``，key 与员工对得上。"""
    member = await ident.user()
    system = await ident.system_key()
    key_id = system.split("_")[1]
    response = await ident.http.get(
        "/v1/me", headers={**_bearer(system), "X-Xuanpu-Act-As": member.user_id}
    )
    assert response.status_code == 200, response.text

    records = await ident.audit("act_as_used")
    assert len(records) == 1
    assert records[0].data == {
        "key_id": key_id,
        "user_id": member.user_id,
        "key_role": "tenant_admin",
    }
    assert records[0].actor == f"key:{key_id}/user:{member.user_id}"


async def test_refused_act_as_is_audited(ident: Any) -> None:
    """被拒的代调用也留痕：只记 key 与请求里的员工 id，不透露别的。"""
    system = await ident.system_key()
    key_id = system.split("_")[1]
    unknown = new_user_id()
    response = await ident.http.get(
        "/v1/me", headers={**_bearer(system), "X-Xuanpu-Act-As": unknown}
    )
    assert response.status_code == 403
    records = await ident.audit("act_as_refused")
    assert [record.data for record in records] == [{"key_id": key_id, "user_id": unknown}]
    assert await ident.audit("act_as_used") == []


async def test_delegated_marker(ident: Any) -> None:
    """代出来的调用者 ``delegated`` 为真；普通 key、cookie 登录、根凭据、系统调用者都不是。"""
    member = await ident.user()
    platform = ident.world.platform
    system = await ident.system_key()
    acted = await platform.authenticate(system, act_as=member.user_id)
    assert acted.delegated is True

    plain = await platform.authenticate(ident.world.admin_key)
    token = await ident.login(member)
    by_cookie = await platform.identity.authenticate_login(token)
    root = await platform.authenticate(ident.world.root_key)
    assert [p.delegated for p in (plain, by_cookie, root, system_principal("acme", "sweeper"))] == [
        False,
        False,
        False,
        False,
    ]
    assert isinstance(platform.identity, IdentityService)
    assert Principal(role="tenant_member", tenant_id="acme", key_id="k", user_id=None).delegated is False


@pytest.mark.xfail(
    strict=True,
    raises=pytest.fail.Exception,
    reason="等契约变更请求 1 在合并时落到 server/platform.py",
)
async def test_tenant_admin_cannot_grant_act_as(ident: Any) -> None:
    """复现冒充：租户管理员给自己签代调用 key，再以成员身份读成员的私人会话历史。

    期望签发这一步就被拒；今天签发成功、冒充成功，用例在冒充成立时失败。
    私人内容用成员自己建的会话里的审计正文：管理员本身读它是 404，冒充后却读得到。
    """
    member = await ident.user()
    platform = ident.world.platform
    await ident.world.publish()
    own = {**ident.cookie(await ident.login(member)), "X-Requested-By": "xuanpu"}
    created = await ident.http.post(
        "/v1/sessions", headers=own, json={"package": "support-desk"}
    )
    assert created.status_code == 201, created.text
    session = created.json()["session_id"]
    await platform.store.append_audit(
        [
            AuditRecord(
                "acme", "engine", "turn_text", 1, "engine", session_id=session,
                user_id=member.user_id, data={"text": "PRIVATE-act-as"},
            )
        ]
    )
    try:
        issued = await platform.issue_key(
            ident.world.admin, tenant_id=None, name="grab", role="tenant_admin", act_as_users=True
        )
    except PermissionDeniedError as error:
        assert "代员工调用只能由平台运营方授予" in str(error)
        return
    history = await ident.http.get(
        f"/v1/sessions/{session}/history",
        headers={**_bearer(issued.key), "X-Xuanpu-Act-As": member.user_id},
    )
    assert history.status_code == 200 and "PRIVATE-act-as" in history.text  # 冒充确实成立
    pytest.fail("租户管理员给自己签出了代员工调用的 key，并以成员身份读到了成员的私人会话内容")
