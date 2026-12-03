"""第一版开关打开时的入口（I1 第 2 波）：主壳接管 ``/`` 等页面，旧的「一次分流」对主人隐藏。

- 开关开着：``/``、``/login``、``/signup``、``/more/*``、``/me/*`` 等主壳路由返回
  ``v1/index.html``；旧租户与运营方用的 ``/workspace/*``、``/admin/*`` 照旧。
- 开关关着：前端路由与原来逐字节一致。
- 主人（影子租户）调旧的 ``/v1/assistant/route``、``/v1/assistant/messages`` 与旧管家的其余入口
  （话题关注、待答、收敛授权、撤回、提议、编组）与旧工作台后端插件路由（含渠道卡片回调）：404；
  旧租户不受影响。
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from server.api.auth import caller
from server.composition import Composer
from server.kernel.config import ServerConfig
from server.kernel.config_sections import V1Config
from server.kernel.owner.tenancy import Principal

if TYPE_CHECKING:
    from tests.server.conftest import World

SHADOW = "own_01JABCDEFGHJKMNPQRSTVWXYZ0"
V1_PAGES = ("/", "/login", "/signup", "/setup", "/verify-email", "/reset-password",
            "/more", "/more/x", "/more/x/y", "/me", "/me/x", "/me/soul/")
WEB_STATIC = Path(__file__).resolve().parents[2] / "web" / "static"


def _composer(*, enabled: bool) -> Composer:
    """只带开关的组合根（不接任何线；本文件只验入口，不验 /v2 的业务）。"""
    if not enabled:
        return Composer(V1Config(enabled=False))
    server = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": base64.b64encode(b"k" * 32).decode()}, "primary_master_key": "k1",
        "v1": {"enabled": True}})
    return Composer(server.v1, server=server)


def _console(tmp_path: Path) -> Path:
    """临时静态目录：旧入口、旧工作台与第一版主壳各一页，外加一个第一版资源。"""
    console = tmp_path / "console"
    (console / "v1").mkdir(parents=True)
    (console / "entry.html").write_text("<title>xuanpu 小院</title>")
    (console / "index.html").write_text("<title>xuanpu 控制台</title>")
    (console / "v1" / "index.html").write_text("<title>玄圃 第一版</title>")
    (console / "v1" / "shell.js").write_text("console.log(1)")
    return console


def _client(app: Any) -> httpx.AsyncClient:
    """不跑生命周期的进程内客户端。"""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://xuanpu")


async def test_v1_root_serves_v1_page(world: World, tmp_path: Path) -> None:
    """开关开着：主壳的各个路由都返回第一版页面，带禁嵌入与协商缓存头。"""
    app = create_app(world.platform, console_dir=_console(tmp_path),
                     composer=_composer(enabled=True))
    async with _client(app) as http:
        for path in V1_PAGES:
            page = await http.get(path)
            assert page.status_code == 200, path
            assert "玄圃 第一版" in page.text, path
            assert page.headers["x-frame-options"] == "DENY"
            assert page.headers["cache-control"] == "no-cache"
        # 旧租户与运营方的工作台、后台照旧
        assert "xuanpu 控制台" in (await http.get("/workspace/functions")).text
        assert "xuanpu 控制台" in (await http.get("/admin/users")).text
        # 第一版资源走现有的 /assets 挂载；HTML 入口不经资源挂载暴露
        assert (await http.get("/assets/v1/shell.js?v=1234567890abcdef")).status_code == 200
        assert (await http.get("/assets/v1/index.html")).status_code == 404
        # 不认识的顶层路径不归主壳
        assert (await http.get("/nope")).status_code == 404


async def test_v1_real_shell_assets_are_served(world: World) -> None:
    """用真的 web/static：主壳页面引用的 /assets/v1/... 资源都能取到。"""
    app = create_app(world.platform, console_dir=WEB_STATIC,
                     composer=_composer(enabled=True))
    async with _client(app) as http:
        page = await http.get("/me/profile")
        assert page.status_code == 200
        assert "/assets/v1/shell.js" in page.text
        for asset in ("/assets/v1/shell.js", "/assets/v1/v1.css", "/assets/v1/me/index.js",
                      "/assets/v1/locales/zh.js"):
            assert (await http.get(asset)).status_code == 200, asset


@pytest.mark.v1_off
async def test_v1_off_root_unchanged(world: World, tmp_path: Path) -> None:
    """开关关着：根路径仍是旧的小院入口，主壳的路由一个都不注册。"""
    app = create_app(world.platform, console_dir=_console(tmp_path),
                     composer=_composer(enabled=False))
    async with _client(app) as http:
        root = await http.get("/")
        assert root.status_code == 200 and "xuanpu 小院" in root.text
        for path in V1_PAGES[1:]:
            assert (await http.get(path)).status_code == 404, path


def _as(principal: Principal, world: World, *, enabled: bool) -> Any:
    """建应用并把调用者固定成给定主体（主人走不到 /v1 的 key，这里直接替换认证依赖）。"""
    app = create_app(world.platform, composer=_composer(enabled=enabled))
    app.dependency_overrides[caller] = lambda: principal
    return app


OWNER = Principal(role="tenant_admin", tenant_id=SHADOW, key_id=None, user_id="u_owner")
ROUTE = ("/v1/assistant/route", {"text": "报销"})
MESSAGES = ("/v1/assistant/messages", {"request_id": "r1", "text": "你好"})


@pytest.mark.parametrize(("path", "body"), [ROUTE, MESSAGES])
async def test_owner_cannot_reach_legacy_one_shot_route(world: World, path: str,
                                                        body: dict[str, Any]) -> None:
    """开关开着：主人调旧的一次分流与旧管家消息入口，一律 404（当作不存在）。"""
    async with _client(_as(OWNER, world, enabled=True)) as http:
        response = await http.post(path, json=body)
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


OLD_SURFACE = [
    ("POST", "/v1/assistant/topic-watches", {"topic": "报销"}),
    ("DELETE", "/v1/assistant/topic-watches/w1", None),
    ("POST", "/v1/assistant/topic-watches/w1/evaluate", {}),
    ("POST", "/v1/assistant/pending/p1/answer", {"text": "好"}),
    ("POST", "/v1/assistant/pending/p1/decide", {"decision": "approve"}),
    ("POST", "/v1/assistant/traces/t1/converge-grant", {}),
    ("POST", "/v1/assistant/actions/r1/a1/undo", {}),
    ("POST", "/v1/assistant/proposals/r1/confirm", {}),
    ("POST", "/v1/assistant/proposals/r1/cancel", {}),
    ("GET", "/v1/assistant/pending", None),
    ("GET", "/v1/assistant/proposals", None),
    ("GET", "/v1/assistant/groups/g1", None),
    ("GET", "/v1/assistant/groups/g1/messages", None),
    ("POST", "/v1/plugins/ext/im-outreach/card-callback",
     {"card_id": "c1", "action": "ignore", "signature": "x"}),
    ("GET", "/v1/plugins/ext/proactive-briefing/daily", None),
    ("POST", "/v1/workspace/files/f1/answers", {"question": "这是什么"}),
    ("POST", "/v1/workspace/butler-deliveries", {"request_id": "r1"}),
    ("GET", "/v1/workspace/butler-deliveries", None),
    ("GET", "/v1/workspace/butler-deliveries/d1", None),
    ("POST", "/v1/workspace/butler-deliveries/d1/cancel", {}),
    ("POST", "/v1/workspace/butler-deliveries/d1/retry", {}),
    ("PUT", "/v1/workspace/files/f1/butler-organization", {"version": 1, "enabled": True}),
]
"""旧管家的其余入口（写的为主，读的也一并）、旧管家的编组只读接口、旧工作台的后端插件路由
（含渠道插件的卡片回调）、旧管家的文件问答与后台整理：主人一律当作不存在。"""


@pytest.mark.parametrize(("method", "path", "body"), OLD_SURFACE)
async def test_owner_cannot_reach_old_butler_surface(world: World, method: str, path: str,
                                                     body: dict[str, Any] | None) -> None:
    """开关开着：主人碰旧管家的其余入口（话题关注、待答、收敛授权、撤回、提议……）也是 404。"""
    async with _client(_as(OWNER, world, enabled=True)) as http:
        response = await http.request(method, path, json=body)
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize(("method", "path", "body"), OLD_SURFACE)
async def test_old_butler_surface_open_to_legacy_tenant(world: World, method: str, path: str,
                                                        body: dict[str, Any] | None) -> None:
    """开关开着：旧租户碰旧管家入口不被这道门挡（路由照常匹配，结果交给原处理函数）。"""
    async with _client(_as(world.admin, world, enabled=True)) as http:
        response = await http.request(method, path, json=body)
    assert response.json().get("error", {}).get("message") != "这个入口已下线：请用第一版的对话"


async def test_old_butler_surface_open_to_owner_when_switch_off(world: World) -> None:
    """开关关着：主人照旧碰得到旧入口（这道门只在第一版开着时关）。"""
    async with _client(_as(OWNER, world, enabled=False)) as http:
        response = await http.get("/v1/assistant/pending")
    assert response.json().get("error", {}).get("message") != "这个入口已下线：请用第一版的对话"


async def test_legacy_tenant_unchanged_when_switch_on(world: World,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """开关开着：旧租户照常走旧分流（这里替换掉分流服务本身，只看入口放不放行）。"""
    from server.contexts.steward.assistant.reminders import RouteOutcome

    async def fake_route(who: Principal, body: Any) -> RouteOutcome:
        return RouteOutcome(session=None, message=f"{who.tenant_id}:{body.text}")

    monkeypatch.setattr(world.platform.assistant, "route", fake_route)
    async with _client(_as(world.admin, world, enabled=True)) as http:
        response = await http.post(ROUTE[0], json=ROUTE[1])
    assert response.status_code == 200, response.text
    assert response.json()["message"] == "acme:报销"
