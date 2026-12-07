"""``/v2/organizations*`` HTTP 接口、唯一管理员 ``X-Xuanpu-Owner`` 越权 403 与开关关闭 404 测试。"""

from __future__ import annotations

import base64
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

from server.api import create_app
from server.composition import Composer, import_event_modules
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.federation.ports import FederationOutbox, MembershipRegistry
from server.kernel.notify.ports import TransactionalMail
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import OwnerId, ScopeIssuer
from tests.fakes.composition import fake_ports
from tests.fakes.federation import FakeFederationNetwork
from tests.server.organization_v3.harness import _AutoFederationBridge
from tests.server.owner.conftest import link_token

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.owner.profiles import DocumentOwnerProfiles
    from server.kernel.owner.scope_issuer import DirectoryScopeIssuer

KEY = base64.b64encode(b"k" * 32).decode()
URL = "http://xuanpu.test"
WRITE = {"X-Requested-By": "xuanpu"}
PASSWORD = "correct horse battery"
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)

REAL_MODULES = [
    "server.composition.core",
    "server.composition.owner",
    "server.composition.gate",
    "server.composition.organization",
]


def _config(*, v3: bool, org_enabled: bool = True) -> ServerConfig:
    """构造第三版组织接口测试配置。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "public_url": URL,
        "v1": {"enabled": True, "owner": {"signup": "open"}},
        "v2": {"enabled": True},
        "v3": {"enabled": v3, "organization": {"enabled": org_enabled}},
    })


class _Site:
    """运行中的第三版 HTTP 应用测试夹具。"""

    def __init__(self, app: Any, composer: Composer, stack: AsyncExitStack) -> None:
        """记下应用、组合根与资源栈。"""
        self.app, self.composer, self._stack = app, composer, stack

    async def browser(self) -> httpx.AsyncClient:
        """独立 cookie 罐的异步客户端。"""
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=URL)
        self._stack.push_async_callback(client.aclose)
        return client

    async def register(self, email: str, *, name: str) -> tuple[httpx.AsyncClient, OwnerId]:
        """注册并登录一位个人主人。"""
        http = await self.browser()
        body = {"email": email, "password": PASSWORD, "display_name": name}
        assert (await http.post("/v2/auth/signup", json=body, headers=WRITE)).status_code == 202
        token = link_token(self.composer.port(TransactionalMail))
        done = await http.post("/v2/auth/verify-email", json={"token": token}, headers=WRITE)
        assert done.status_code == 200, done.text
        return http, OwnerId(done.json()["owner_id"])


@asynccontextmanager
async def _site(world: Any, *, v3: bool = True, org_enabled: bool = True) -> AsyncIterator[_Site]:
    """启动挂了 ``server.composition.organization`` 与真实 ``/v2/organizations*`` 的应用。"""
    cfg = _config(v3=v3, org_enabled=org_enabled)
    # 共享同一套 FakeFederationNetwork（带自动节点登记桥接，模拟 O1 读目录）
    network = FakeFederationNetwork(lambda: T0)
    holder: dict[str, Composer] = {}

    class _LazyBridge:
        """资源打开后取真实 profiles/issuer 的互联测试桥。"""

        def _inner(self) -> _AutoFederationBridge:
            """构造委托桥。"""
            comp = holder["c"]
            profiles = cast("DocumentOwnerProfiles", comp.port(OwnerProfiles))
            issuer = cast("DirectoryScopeIssuer", comp.port(ScopeIssuer))
            return _AutoFederationBridge(network, profiles, issuer)

        async def create_admin_binding(self, *a: Any, **kw: Any) -> Any:
            """建管理员绑定。"""
            return await self._inner().create_admin_binding(*a, **kw)

        async def issue_invite(self, *a: Any, **kw: Any) -> Any:
            """签发邀请。"""
            return await self._inner().issue_invite(*a, **kw)

        async def accept_invite(self, *a: Any, **kw: Any) -> Any:
            """接受邀请。"""
            return await self._inner().accept_invite(*a, **kw)

        async def leave(self, *a: Any, **kw: Any) -> Any:
            """退出绑定。"""
            return await self._inner().leave(*a, **kw)

        async def get_binding(self, *a: Any, **kw: Any) -> Any:
            """查绑定。"""
            return await self._inner().get_binding(*a, **kw)

        async def list_bindings(self, *a: Any, **kw: Any) -> Any:
            """列绑定。"""
            return await self._inner().list_bindings(*a, **kw)

        async def send(self, *a: Any, **kw: Any) -> Any:
            """发信封。"""
            return await self._inner().send(*a, **kw)

    bridge = _LazyBridge()
    overrides: dict[type[Any], object] = {}
    if v3:
        overrides = {MembershipRegistry: bridge, FederationOutbox: bridge}

    import importlib

    composer = Composer(cfg.v1, server=cfg, overrides=overrides, v2=cfg.v2, v3=cfg.v3)
    import_event_modules()
    for path in REAL_MODULES:
        importlib.import_module(path).compose(composer)
    # 补齐未加载线的其余端口，但不顶掉 CommandBus，让组合根用真 GovernedGate(table="v3") 造真总线
    taken = set(composer.ports()) | composer.promised_ports() | {CommandBus}
    for port_type, impl in fake_ports(v2=composer.v2_active(), v3=composer.v3_active()).items():
        if port_type not in taken:
            composer.provide(port_type, impl)
    composer.finish()
    holder["c"] = composer
    app = create_app(world.platform, composer=composer)
    async with AsyncExitStack() as stack:
        await stack.enter_async_context(app.router.lifespan_context(app))
        yield _Site(app, composer, stack)


async def test_v2_organizations_full_lifecycle_and_not_org_admin_403(world: Any) -> None:
    """完整 HTTP 链路：建组织、切组织管席位/交接/目标(≤5)/交办、非管理员 403 ``not_org_admin``。"""
    async with _site(world, v3=True) as site:
        zhang_http, _zhang_id = await site.register("zhang@example.com", name="张三")
        li_http, _li_id = await site.register("li@example.com", name="李四")

        # 1. 张三创建组织玄圃
        created = await zhang_http.post(
            "/v2/organizations",
            json={"display_name": "星辰工作室", "locale": "zh-CN", "timezone": "Asia/Shanghai"},
            headers=WRITE,
        )
        assert created.status_code == 200, created.text
        org_id = created.json()["data"]["org_owner_id"]
        assert org_id.startswith("own_")

        # 2. 张三在 GET /v2/organizations 与 GET /v2/me 里看到管理的组织；李四看不到
        listed = await zhang_http.get("/v2/organizations")
        assert listed.status_code == 200
        assert [o["org_owner_id"] for o in listed.json()["organizations"]] == [org_id]

        me_zhang = await zhang_http.get("/v2/me")
        assert me_zhang.status_code == 200
        assert me_zhang.json()["managed_organizations"][0]["org_owner_id"] == org_id

        # 3. 张三带 X-Xuanpu-Owner 切进组织管席位、交接、目标与交办
        org_read = {"X-Xuanpu-Owner": org_id}
        org_write = {**WRITE, "X-Xuanpu-Owner": org_id}

        # 李四加入组织成为普通成员，再带 X-Xuanpu-Owner 访问组织接口一律 403 not_org_admin
        org_scope = await cast("ScopeIssuer", site.composer.port(ScopeIssuer)).org_admin(
            _zhang_id, OwnerId(org_id),
        )
        li_scope = await cast("ScopeIssuer", site.composer.port(ScopeIssuer)).owner(_li_id)
        reg = cast("MembershipRegistry", site.composer.port(MembershipRegistry))
        binding = await reg.accept_invite(li_scope, await reg.issue_invite(org_scope))

        denied = await li_http.get("/v2/organizations/seats", headers=org_read)
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "not_org_admin"

        # 管理员创建成员席位
        seat_res = await zhang_http.post(
            "/v2/organizations/seats",
            json={
                "seat_id": "seat_reimburse",
                "name": "报销审核",
                "responsibility": "审核报销单据",
                "sla_hours": 24,
                "permissions": ["approval.expense"],
                "holder_kind": "member",
                "member_binding_id": str(binding.binding_id),
                "is_approver": True,
            },
            headers=org_write,
        )
        assert seat_res.status_code == 200, seat_res.text
        assert seat_res.json()["ok"] is True, f"reason={seat_res.json().get('reason')!r} waiting={seat_res.json().get('waiting')!r}"
        seats = await zhang_http.get("/v2/organizations/seats", headers=org_read)
        assert seats.status_code == 200
        assert [s["seat_id"] for s in seats.json()["seats"]] == ["seat_reimburse"]

        # 派活到席位并查询
        asg_res = await zhang_http.post(
            "/v2/organizations/assignments",
            json={"seat_id": "seat_reimburse", "brief": "审 12 月报销"},
            headers=org_write,
        )
        assert asg_res.status_code == 200, asg_res.text
        asgs = await zhang_http.get("/v2/organizations/assignments", headers=org_read)
        assert asgs.status_code == 200
        assert len(asgs.json()["assignments"]) == 1

        # 交接席位为匠人坐，历史交办保留
        handover = await zhang_http.post(
            "/v2/organizations/seats/seat_reimburse/handover",
            json={"holder_kind": "artisan", "artisan_id": "expense-auditor"},
            headers=org_write,
        )
        assert handover.status_code == 200, handover.text
        assert handover.json()["data"]["holder_kind"] == "artisan"
        asgs_after = await zhang_http.get("/v2/organizations/assignments", headers=org_read)
        assert len(asgs_after.json()["assignments"]) == 1

        # 设置 5 条目标成功，第 6 条 429 quota_exceeded；停用 1 条后再建成功
        for i in range(1, 6):
            g_res = await zhang_http.post(
                "/v2/organizations/goals",
                json={
                    "goal_id": f"goal_{i}",
                    "title": f"组织目标 {i}",
                    "why": "聚焦核心交付",
                    "deadline": "2027-03-31",
                    "responsible_seat_id": "seat_reimburse",
                    "priority": i,
                },
                headers=org_write,
            )
            assert g_res.status_code == 200, g_res.text

        g6 = await zhang_http.post(
            "/v2/organizations/goals",
            json={
                "goal_id": "goal_6",
                "title": "第六条",
                "why": "超限",
                "deadline": "2027-03-31",
                "responsible_seat_id": "seat_reimburse",
                "priority": 5,
            },
            headers=org_write,
        )
        assert g6.status_code == 429
        assert g6.json()["error"]["code"] == "quota_exceeded"

        ret = await zhang_http.delete("/v2/organizations/goals/goal_2", headers=org_write)
        assert ret.status_code == 200
        assert ret.json()["data"]["state"] == "retired"

        goals = await zhang_http.get("/v2/organizations/goals", headers=org_read)
        assert goals.status_code == 200
        assert len(goals.json()["goals"]) == 4


@pytest.mark.parametrize(("v3_on", "org_on"), [(False, True), (True, False)])
async def test_v2_organizations_404_when_v3_or_segment_disabled(
    world: Any, v3_on: bool, org_on: bool,
) -> None:
    """``v3.enabled=False`` 或 ``v3.organization.enabled=False`` 时，路由返回空，访问一律 404。"""
    async with _site(world, v3=v3_on, org_enabled=org_on) as site:
        http, _ = await site.register("off@example.com", name="关开关")
        assert (await http.get("/v2/organizations")).status_code == 404
        assert (await http.post(
            "/v2/organizations",
            json={"display_name": "测", "locale": "zh-CN", "timezone": "Asia/Shanghai"},
            headers=WRITE,
        )).status_code == 404
        assert (await http.get("/v2/organizations/seats")).status_code == 404
