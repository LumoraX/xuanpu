"""HTTP ``require_scope`` 组织/隔间头签发与 ``GET /v2/me`` 第三版字段测试（W4-0b Task 5）。"""

from __future__ import annotations

import base64
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import httpx

from server.api import create_app
from server.composition import compose_all
from server.kernel.config import ServerConfig
from server.kernel.notify.ports import TransactionalMail
from server.kernel.owner.directory import OwnerDirectory
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import Preferences, ProfileStore
from server.kernel.scope import (
    Actor,
    Compartment,
    CompartmentAccess,
    OrgAdminVerifier,
    OwnerId,
    Scope,
    new_owner_id,
)
from server.kernel.storage.ports import Storage
from tests.fakes.scope import FakeCompartmentAccess, FakeOrgAdminVerifier
from tests.server.owner.conftest import link_token

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.composition import Composer

KEY = base64.b64encode(b"k" * 32).decode()
MODULES = ["server.composition.core", "server.composition.owner", "tests.fakes.composition_filler"]
URL = "http://xuanpu.test"
WRITE = {"X-Requested-By": "xuanpu"}
PASSWORD = "correct horse battery"
V1_ME_KEYS = {
    "owner_id",
    "email",
    "display_name",
    "locale",
    "timezone",
    "model_configured",
    "login_methods",
    "preferences",
}
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


def _config(*, v3: bool) -> ServerConfig:
    """第一、二版开着，第三版按参数开关的配置。"""
    return ServerConfig.model_validate(
        {
            "data_dir": "/var/lib/xuanpu",
            "root_key_hash": "a" * 64,
            "master_keys": {"k1": KEY},
            "primary_master_key": "k1",
            "public_url": URL,
            "v1": {"enabled": True, "owner": {"signup": "open"}},
            "v2": {"enabled": True},
            "v3": {"enabled": v3},
        }
    )


class _Site:
    """运行中的应用夹具。"""

    def __init__(self, app: Any, composer: Composer, stack: AsyncExitStack) -> None:
        """记下应用、组合根与收尾栈。"""
        self.app, self.composer, self._stack = app, composer, stack

    async def browser(self) -> httpx.AsyncClient:
        """造一个带独立 cookie 罐的浏览器客户端。"""
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=URL)
        self._stack.push_async_callback(client.aclose)
        return client

    async def register(self, email: str, *, name: str) -> tuple[httpx.AsyncClient, OwnerId]:
        """完成注册验证登录，返回浏览器客户端与主人号。"""
        http = await self.browser()
        body = {"email": email, "password": PASSWORD, "display_name": name}
        assert (await http.post("/v2/auth/signup", json=body, headers=WRITE)).status_code == 202
        token = link_token(self.composer.port(TransactionalMail))
        done = await http.post("/v2/auth/verify-email", json={"token": token}, headers=WRITE)
        assert done.status_code == 200, done.text
        return http, OwnerId(done.json()["owner_id"])

    async def create_org(self, *, display_name: str = "组织甲") -> OwnerId:
        """在目录与文档库里建立一个组织主人（无口令登录）。"""
        org_id = new_owner_id()
        directory = cast("OwnerDirectory", self.composer.port(OwnerDirectory))
        await directory.create_organization(org_id, now=T0)
        storage = cast("Storage", self.composer.port(Storage))
        profiles = ProfileStore(storage)
        org_scope = Scope(org_id, Compartment.private(), Actor("system", "test"))
        async with storage.unit_of_work(org_scope) as uow:
            await profiles.create(
                uow,
                org_scope,
                OwnerProfile(
                    owner_id=org_id,
                    display_name=display_name,
                    email=None,
                    locale="zh-CN",
                    timezone="Asia/Shanghai",
                    kind="organization",
                ),
                Preferences(),
            )
        return org_id


@asynccontextmanager
async def _site(
    world: Any, *, v3: bool, overrides: dict[type[Any], object] | None = None
) -> AsyncIterator[_Site]:
    """启动真实 FastAPI 应用与组合根。"""
    composer = compose_all(_config(v3=v3), modules=MODULES, overrides=overrides)
    app = create_app(world.platform, composer=composer)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(app.router.lifespan_context(app))
        yield _Site(app, composer, stack)


async def test_v3_off_ignores_headers_and_keeps_me_shape(world: Any) -> None:
    """``v3=False`` 时 ``X-Xuanpu-Owner`` / ``X-Xuanpu-Compartment`` 被忽略，``/v2/me`` 不出新键。"""
    async with _site(world, v3=False) as s:
        http, person_id = await s.register("v3off@example.com", name="甲")
        res = await http.get(
            "/v2/me",
            headers={
                "X-Xuanpu-Owner": "own_org_other",
                "X-Xuanpu-Compartment": "realm:org_a",
            },
        )
        assert res.status_code == 200
        body = res.json()
        assert body["owner_id"] == person_id
        assert set(body) == V1_ME_KEYS


async def test_v3_on_org_switch_headers_and_me_fields(world: Any) -> None:
    """``v3=True`` 时：管理员切组织、非管理员 403 not_org_admin、同时带 realm 隔间 400。"""
    org_admins = FakeOrgAdminVerifier()
    async with _site(world, v3=True, overrides={OrgAdminVerifier: org_admins}) as s:
        admin_http, admin_id = await s.register("admin@example.com", name="管理员")
        other_http, _other_id = await s.register("other@example.com", name="路人")
        org_id = await s.create_org(display_name="玄圃组织")
        org_admins.grant(str(admin_id), str(org_id), display_name="玄圃组织", binding_id="bnd_1")

        # 个人视角 /v2/me 带三个新字段
        me_person = await admin_http.get("/v2/me")
        assert me_person.status_code == 200
        body_p = me_person.json()
        assert set(body_p) == V1_ME_KEYS | {"kind", "actor_owner_id", "managed_organizations"}
        assert body_p["owner_id"] == admin_id
        assert body_p["kind"] == "person"
        assert body_p["actor_owner_id"] == admin_id
        assert body_p["managed_organizations"] == [
            {"org_owner_id": str(org_id), "display_name": "玄圃组织", "binding_id": "bnd_1"}
        ]

        # 管理员带 X-Xuanpu-Owner 切到组织视角
        me_org = await admin_http.get("/v2/me", headers={"X-Xuanpu-Owner": str(org_id)})
        assert me_org.status_code == 200, me_org.text
        body_o = me_org.json()
        assert body_o["owner_id"] == org_id
        assert body_o["kind"] == "organization"
        assert body_o["actor_owner_id"] == admin_id
        assert body_o["display_name"] == "玄圃组织"
        assert body_o["managed_organizations"] == body_p["managed_organizations"]

        # 组织头 + private 隔间头允许
        me_org_priv = await admin_http.get(
            "/v2/me",
            headers={"X-Xuanpu-Owner": str(org_id), "X-Xuanpu-Compartment": "private"},
        )
        assert me_org_priv.status_code == 200

        # 非管理员带 X-Xuanpu-Owner 回 403 not_org_admin
        denied = await other_http.get("/v2/me", headers={"X-Xuanpu-Owner": str(org_id)})
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "not_org_admin"

        # 同时带组织头与 realm 隔间头回 400
        conflict = await admin_http.get(
            "/v2/me",
            headers={"X-Xuanpu-Owner": str(org_id), "X-Xuanpu-Compartment": "realm:org_a"},
        )
        assert conflict.status_code == 400
        assert conflict.json()["error"]["code"] == "invalid_request"


async def test_v3_on_compartment_access_read_vs_write(world: Any) -> None:
    """``X-Xuanpu-Compartment`` 按读写分别核 ``CompartmentAccess.can_enter``；已退出写回 403 compartment_closed。"""
    access = FakeCompartmentAccess()
    async with _site(world, v3=True, overrides={CompartmentAccess: access}) as s:
        http, person_id = await s.register("member@example.com", name="成员")
        realm_open = Compartment("realm", "org_open")
        realm_ro = Compartment("realm", "org_ro")
        realm_closed = Compartment("realm", "org_closed")
        access.open(str(person_id), realm_open)
        access.close(str(person_id), realm_ro, readable=True)
        access.close(str(person_id), realm_closed, readable=False)

        # 开着的隔间读写都放行
        ok_read = await http.get("/v2/me", headers={"X-Xuanpu-Compartment": "realm:org_open"})
        assert ok_read.status_code == 200
        ok_write = await http.put(
            "/v2/me/preferences",
            json={"tianyan": True},
            headers=WRITE | {"X-Xuanpu-Compartment": "realm:org_open"},
        )
        assert ok_write.status_code == 200

        # 已退出但允许只读：GET 允许、PUT 回 403 compartment_closed
        ro_read = await http.get("/v2/me", headers={"X-Xuanpu-Compartment": "realm:org_ro"})
        assert ro_read.status_code == 200
        ro_write = await http.put(
            "/v2/me/preferences",
            json={"tianyan": False},
            headers=WRITE | {"X-Xuanpu-Compartment": "realm:org_ro"},
        )
        assert ro_write.status_code == 403
        assert ro_write.json()["error"]["code"] == "compartment_closed"

        # 已退出且不可读：GET 与 PUT 都回 403 compartment_closed
        closed_read = await http.get(
            "/v2/me", headers={"X-Xuanpu-Compartment": "realm:org_closed"}
        )
        assert closed_read.status_code == 403
        assert closed_read.json()["error"]["code"] == "compartment_closed"
        closed_write = await http.put(
            "/v2/me/preferences",
            json={"tianyan": False},
            headers=WRITE | {"X-Xuanpu-Compartment": "realm:org_closed"},
        )
        assert closed_write.status_code == 403
        assert closed_write.json()["error"]["code"] == "compartment_closed"

        # 格式不合法的隔间头回 400
        bad = await http.get("/v2/me", headers={"X-Xuanpu-Compartment": "bogus"})
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "invalid_request"
