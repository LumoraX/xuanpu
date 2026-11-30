"""进程级插件挂卸只给平台管理员、不用重启即可挂回、每次操作留痕（L14 第 4 条）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api.app import create_app
from server.kernel.owner.tenancy import Principal
from server.kernel.plugins.host import PLATFORM_AUDIT_SCOPE
from server.kernel.plugins.models import BackendPluginManifest, PluginHealth
from server.kernel.storage.controlplane import AuditQuery

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.plugins.host import PluginContext

_PLUGIN = "custom-records"


@pytest.fixture
async def http(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """以真实凭据（Bearer）调用接口的 HTTP 客户端。"""
    app = create_app(world.platform)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


def _bearer(key: str) -> dict[str, str]:
    """组装 Bearer 凭据请求头。"""
    return {"Authorization": f"Bearer {key}"}


def _state(world: Any, plugin_id: str) -> str:
    """读宿主里某个插件当前的状态。"""
    return str(world.platform.plugins.record(plugin_id).state)


async def _audit(world: Any, kind: str) -> list[Any]:
    """查平台作用域下某种控制面留痕。"""
    return list(
        await world.platform.store.query_audit(PLATFORM_AUDIT_SCOPE, AuditQuery(kind=kind))
    )


class _FlakyPlugin:
    """挂载成败可控的测试插件：``fail_next`` 为真时下一次挂载抛错，用来造出 ``failed`` 状态。"""

    def __init__(self, *, fail_next: bool) -> None:
        """设定下一次挂载是否失败。"""
        self.manifest = BackendPluginManifest(
            plugin_id="flaky-ext",
            version="0.0.1",
            display_name="时好时坏的插件",
            description="挂载成败由测试控制",
            trust_level="in_process_verified",
        )
        self.fail_next = fail_next

    async def mount(self, ctx: PluginContext) -> None:
        """按 ``fail_next`` 失败，或注册一条路由。"""
        if self.fail_next:
            raise RuntimeError("故意失败")
        ctx.add_route("GET", "ping", self._ping)

    async def _ping(self, who: Principal, _subpath: str, _payload: dict[str, Any]) -> dict[str, Any]:
        """探活路由。"""
        _ = who
        return {"pong": True}

    async def health(self) -> PluginHealth:
        """总是健康。"""
        return PluginHealth(ok=True, detail="ok", checked_at=datetime.now(UTC))

    async def unmount(self, *, drain_timeout: float = 15.0) -> None:
        """无私有资源。"""
        _ = drain_timeout


async def _failed_flaky(world: Any) -> _FlakyPlugin:
    """登记一个挂载失败、处于 ``failed`` 状态的插件。"""
    plugin = _FlakyPlugin(fail_next=True)
    host = world.platform.plugins
    host.register(plugin)
    with pytest.raises(RuntimeError):
        await host.mount("flaky-ext")
    assert _state(world, "flaky-ext") == "failed"
    return plugin


async def test_tenant_admin_cannot_unmount(world: Any, http: httpx.AsyncClient) -> None:
    """租户管理员卸进程级插件得 403，插件仍在线、不留痕。"""
    resp = await http.post(f"/v1/plugins/{_PLUGIN}/unmount", headers=_bearer(world.admin_key))
    assert resp.status_code == 403, resp.text
    assert _state(world, _PLUGIN) == "mounted"

    resp = await http.post(f"/v1/plugins/{_PLUGIN}/mount", headers=_bearer(world.admin_key))
    assert resp.status_code == 403, resp.text
    assert await _audit(world, "plugin_unmounted") == []


async def test_platform_admin_unmount_then_mount_without_restart(
    world: Any, http: httpx.AsyncClient,
) -> None:
    """平台管理员卸了再挂，插件回到 mounted、路由可用，两次操作各一条留痕。"""
    root = _bearer(world.root_key)
    resp = await http.post(f"/v1/plugins/{_PLUGIN}/unmount", headers=root)
    assert resp.status_code == 200, resp.text
    assert resp.json()["state"] == "unmounted"

    resp = await http.post(f"/v1/plugins/{_PLUGIN}/mount", headers=root)
    assert resp.status_code == 200, resp.text
    assert resp.json()["state"] == "mounted"

    alice = Principal(role="tenant_member", tenant_id="acme", user_id="usr_ops", key_id=None)
    listed = await world.platform.plugins.dispatch_http(_PLUGIN, "GET", "items", alice, {})
    assert listed == {"items": []}

    unmounted = await _audit(world, "plugin_unmounted")
    mounted = await _audit(world, "plugin_mounted")
    assert len(unmounted) == 1 and len(mounted) == 1
    assert unmounted[0].data == {"plugin_id": _PLUGIN, "before": "mounted", "after": "unmounted"}
    assert mounted[0].data == {"plugin_id": _PLUGIN, "before": "unmounted", "after": "mounted"}
    assert unmounted[0].actor == mounted[0].actor == "key:root"


async def test_mount_only_remounts_unmounted_plugins(
    world: Any, http: httpx.AsyncClient,
) -> None:
    """对已挂载的插件 mount 原样返回、不重复挂路由；对 failed 的插件 mount 得 409。"""
    root = _bearer(world.root_key)
    before = world.platform.plugins.record(_PLUGIN)
    resp = await http.post(f"/v1/plugins/{_PLUGIN}/mount", headers=root)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["state"] == "mounted"
    assert body["routes"] == list(before.routes)
    after = world.platform.plugins.record(_PLUGIN)
    assert after.mounted_at == before.mounted_at
    assert after.routes == before.routes

    await _failed_flaky(world)
    resp = await http.post("/v1/plugins/flaky-ext/mount", headers=root)
    assert resp.status_code == 409, resp.text
    assert _state(world, "flaky-ext") == "failed"

    resp = await http.post("/v1/plugins/no-such/mount", headers=root)
    assert resp.status_code == 404, resp.text


async def test_failed_plugin_retries_via_unmount_then_mount(
    world: Any, http: httpx.AsyncClient,
) -> None:
    """挂载失败的插件：平台管理员先卸成 unmounted，再 mount 就能重试挂上。"""
    root = _bearer(world.root_key)
    plugin = await _failed_flaky(world)
    plugin.fail_next = False

    resp = await http.post("/v1/plugins/flaky-ext/unmount", headers=root)
    assert resp.status_code == 200 and resp.json()["state"] == "unmounted", resp.text
    resp = await http.post("/v1/plugins/flaky-ext/mount", headers=root)
    assert resp.status_code == 200 and resp.json()["state"] == "mounted", resp.text

    [unmounted] = await _audit(world, "plugin_unmounted")
    assert unmounted.data == {"plugin_id": "flaky-ext", "before": "failed", "after": "unmounted"}


async def test_failed_remount_is_audited_and_raised(world: Any) -> None:
    """挂回时插件挂载抛错：记一条 plugin_mount_failed（含原因），错误照常上抛给调用方。"""
    plugin = _FlakyPlugin(fail_next=False)
    host = world.platform.plugins
    host.register(plugin)
    await host.mount("flaky-ext")
    await host.unmount("flaky-ext")
    plugin.fail_next = True

    app = create_app(world.platform)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post("/v1/plugins/flaky-ext/mount", headers=_bearer(world.root_key))
    assert resp.status_code == 500, resp.text
    assert _state(world, "flaky-ext") == "failed"

    [failed] = await _audit(world, "plugin_mount_failed")
    assert failed.data == {
        "plugin_id": "flaky-ext", "before": "unmounted", "after": "failed", "error": "故意失败",
    }
    assert await _audit(world, "plugin_mounted") == []
