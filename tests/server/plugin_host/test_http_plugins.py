"""HTTP ``/v2/plugins*`` 接口与严格沙盒 CSP 托管测试（M2）。"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI

from server.api.v2 import mount
from server.composition import Composer, compose_all, lane_modules
from server.kernel.config import ServerConfig
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.config_sections.v3 import V3_SEGMENTS
from server.kernel.errors import PlatformError
from server.kernel.plugins.host_v3.ui_assets import SANDBOX_CSP
from server.kernel.plugins.ports import OwnerPluginHost
from server.kernel.scope import ScopeIssuer
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.plugins import build_archive
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from starlette.requests import Request

KEY = base64.b64encode(b"k" * 32).decode()
FILLER = "tests.fakes.composition_filler"


def _config(*, v3: bool, plugin_host: bool = True) -> ServerConfig:
    """构造第一、二、三版配置（显式控制 ``v3`` 与 ``plugin_host``）。"""
    v2_sections = {name: {"enabled": True} for name in V2_SEGMENTS}
    v3_sections = {
        name: {"enabled": plugin_host if name == "plugin_host" else True}
        for name in V3_SEGMENTS
    }
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True, **v2_sections},
        "v3": {"enabled": v3, **v3_sections},
    })


def _make_app(composer: Composer) -> FastAPI:
    """挂上 ``/v2`` 与统一 ``PlatformError`` 错误信封处理器。"""
    from fastapi.responses import JSONResponse

    app = FastAPI()

    @app.exception_handler(PlatformError)
    async def _on_platform_error(_request: Request, exc: PlatformError) -> JSONResponse:
        return JSONResponse({"error": {"code": exc.code, "message": str(exc)}}, status_code=exc.status)

    mount(app, composer)
    return app


def _skin_archive(version: str = "1.0.0", html: str = "<h1>Zen Courtyard</h1>") -> bytes:
    """构造一个带前端皮肤静态资源的统一插件归档。"""
    manifest = (
        "id: demo.skin.courtyard\n"
        f"version: {version}\n"
        "kind: skin\n"
        "isolation: frontend\n"
        "displayName:\n"
        "  zh-CN: 小院皮肤\n"
        "  en: Courtyard Skin\n"
        "permissions:\n"
        "  network: []\n"
        "  memory.write: []\n"
        "  effects: []\n"
        "compat:\n"
        "  kernel: '>=1.0 <2'\n"
        "  spec: plugin/1\n"
    )
    return build_archive({
        "plugin.yaml": manifest,
        "ui/index.html": html,
        "ui/style.css": "body { color: #222; }\n",
    })


def _compose_with_memory(*, v3: bool, plugin_host: bool = True) -> Composer:
    """在内存存储上组合完整 ``v3`` 后端用于 HTTP 集成测试。"""
    storage = MemoryStorage()
    return compose_all(
        _config(v3=v3, plugin_host=plugin_host),
        modules=[*lane_modules(), FILLER],
        overrides={Storage: storage, ScopeIssuer: FakeScopeIssuer()},
    )


async def test_v2_plugins_routes_404_when_disabled() -> None:
    """``v3.plugin_host`` 关闭时，全部 ``/v2/plugins*`` 路由一律 404。"""
    composer = _compose_with_memory(v3=False)
    app = _make_app(composer)
    headers = {"X-Test-Owner": "own_a"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for method, path in (
            ("GET", "/v2/plugins"),
            ("GET", "/v2/plugins/ui"),
            ("GET", "/v2/plugins/ui/demo.skin.courtyard/assets/ui/index.html"),
            ("POST", "/v2/plugins/demo.skin.courtyard/toggle"),
            ("POST", "/v2/plugins/demo.skin.courtyard/rollback"),
            ("DELETE", "/v2/plugins/demo.skin.courtyard"),
        ):
            resp = await client.request(method, path, headers=headers)
            assert resp.status_code == 404, (method, path, resp.text)


async def test_v2_plugins_lifecycle_ui_descriptors_and_strict_csp() -> None:
    """全链路验证 ``/v2/plugins*``：安装、按主人隔离、开关、回退、卸载与严格沙盒 CSP 静态资产托管。"""
    composer = _compose_with_memory(v3=True)
    app = _make_app(composer)
    host: Any = composer.port(OwnerPluginHost)
    scope_a = scope_for("own_a")

    await host.install(scope_a, _skin_archive("1.0.0", "<h1>v1</h1>"), signature=None, risk_accepted=True)
    await host.install(scope_a, _skin_archive("1.1.0", "<h1>v2</h1>"), signature=None, risk_accepted=True)

    headers_a = {"X-Test-Owner": "own_a"}
    headers_b = {"X-Test-Owner": "own_b"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1. 列表与跨主人隔离
        resp_a = await client.get("/v2/plugins", headers=headers_a)
        assert resp_a.status_code == 200
        assert [item["plugin_id"] for item in resp_a.json()["items"]] == ["demo.skin.courtyard"]
        assert resp_a.json()["items"][0]["version"] == "1.1.0"

        resp_b = await client.get("/v2/plugins", headers=headers_b)
        assert resp_b.status_code == 200
        assert resp_b.json()["items"] == []

        # 2. UI 描述符不含 allow-same-origin
        ui_resp = await client.get("/v2/plugins/ui", headers=headers_a)
        assert ui_resp.status_code == 200
        [desc] = ui_resp.json()["items"]
        assert desc["mode"] == "sandbox_iframe"
        assert desc["sandbox"] == "allow-scripts"
        assert "allow-same-origin" not in desc["sandbox"]
        assert desc["entry_url"] == "/v2/plugins/ui/demo.skin.courtyard/assets/ui/index.html"

        # 3. 资产路由强制严格 CSP 头、禁止路径穿越、且主人 B 读不到
        asset_resp = await client.get(desc["entry_url"], headers=headers_a)
        assert asset_resp.status_code == 200
        assert asset_resp.text == "<h1>v2</h1>"
        assert asset_resp.headers["content-security-policy"] == SANDBOX_CSP
        assert "allow-same-origin" not in asset_resp.headers["content-security-policy"]
        assert asset_resp.headers["x-content-type-options"] == "nosniff"

        b_asset = await client.get(desc["entry_url"], headers=headers_b)
        assert b_asset.status_code == 404

        traversal = await client.get(
            "/v2/plugins/ui/demo.skin.courtyard/assets/ui/..%2Fplugin.yaml", headers=headers_a
        )
        assert traversal.status_code in (400, 404)

        # 4. 停用后 UI 描述符与资产立即不可见
        off = await client.post(
            "/v2/plugins/demo.skin.courtyard/toggle",
            json={"enabled": False},
            headers=headers_a,
        )
        assert off.status_code == 200
        assert off.json()["ok"] is True
        assert off.json()["data"]["enabled"] is False
        assert off.json()["undo"] is not None

        assert (await client.get("/v2/plugins/ui", headers=headers_a)).json()["items"] == []
        assert (await client.get(desc["entry_url"], headers=headers_a)).status_code == 404

        # 5. 重新启用并回退到 1.0.0，资产内容切回 v1
        on = await client.post(
            "/v2/plugins/demo.skin.courtyard/toggle",
            json={"enabled": True},
            headers=headers_a,
        )
        assert on.status_code == 200 and on.json()["data"]["enabled"] is True

        rb = await client.post("/v2/plugins/demo.skin.courtyard/rollback", headers=headers_a)
        assert rb.status_code == 200
        assert rb.json()["data"]["version"] == "1.0.0"
        v1_asset = await client.get(desc["entry_url"], headers=headers_a)
        assert v1_asset.status_code == 200 and v1_asset.text == "<h1>v1</h1>"

        # 6. 卸载
        deleted = await client.delete(
            "/v2/plugins/demo.skin.courtyard",
            params={"data_action": "delete"},
            headers=headers_a,
        )
        assert deleted.status_code == 200
        assert deleted.json()["data"]["data_action"] == "delete"
        assert (await client.get("/v2/plugins", headers=headers_a)).json()["items"] == []
