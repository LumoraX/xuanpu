"""组合根的生命周期：延迟取端口、异步资源、就绪回调，与控制面后端发现的容错。"""

from __future__ import annotations

import base64
import sys
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

import server.kernel.storage.controlplane.backends as backends
from server.api import create_app
from server.composition import Composer, PortNotReady, compose_all
from server.kernel.commands import CommandBus
from server.kernel.config import ConfigError, ServerConfig
from server.kernel.config_sections import V1Config
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.composition_lazy_a import EVENTS
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

KEY = base64.b64encode(b"k" * 32).decode()
LAZY = ["tests.fakes.composition_lazy_a", "tests.fakes.composition_lazy_b"]
"""前一个模块要 Storage，后一个模块经异步资源提供它（与文件名顺序一致）。"""


def enabled_config() -> ServerConfig:
    """第一版开着、测试认证开着的配置。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True}})


@pytest.mark.v2_off
async def test_lazy_port_from_later_resource() -> None:
    """先调的模块拿 Lazy；资源按登记顺序打开、倒序关掉；打开之前与关掉之后取不到。"""
    EVENTS.clear()
    composer = compose_all(enabled_config(), modules=LAZY)
    lazy = composer.require(Storage)
    with pytest.raises(PortNotReady, match="Storage"):
        lazy.get()
    assert CommandBus not in composer.ports()  # 总线要等闸门这项资源打开
    assert EVENTS == []
    async with composer.run():
        assert EVENTS == ["open:storage", "open:gate", "ready:MemoryStorage"]
        assert isinstance(lazy.get(), MemoryStorage)
        bus = cast("CommandBus", composer.port(CommandBus))
        result = await bus.dispatch(scope_for("own_a"), "lazy.ping", {})
        assert result.ok and result.data == {"storage": "MemoryStorage", "owner": "own_a"}
    assert EVENTS[-2:] == ["close:gate", "close:storage"]
    with pytest.raises(PortNotReady, match="还没就绪"):
        lazy.get()


def test_lazy_before_compose_all_finished_raises() -> None:
    """compose_all 收尾之前取 Lazy：清楚地报错。"""
    composer = Composer(V1Config(enabled=True))
    lazy = composer.require(Storage)
    with pytest.raises(PortNotReady, match="compose_all 还没收尾"):
        lazy.get()


def test_resource_conflicts_raise() -> None:
    """资源重名、资源要交出的端口已有实现（或反过来）都报错。"""
    composer = Composer(V1Config(enabled=True))

    @asynccontextmanager
    async def factory(config: ServerConfig) -> AsyncIterator[object]:
        yield object()

    composer.add_resource("db", factory, provides=Storage)
    with pytest.raises(ValueError, match="资源 db"):
        composer.add_resource("db", factory)
    with pytest.raises(ValueError, match="Storage"):
        composer.provide(Storage, object())
    with pytest.raises(ValueError, match="Storage"):
        composer.add_resource("db2", factory, provides=Storage)


@pytest.mark.v2_off
async def test_app_lifespan_runs_resources(world: Any) -> None:
    """应用生命周期里打开资源、调就绪回调；请求经资源提供的存储办成；停机倒序关掉。"""
    EVENTS.clear()
    composer = compose_all(enabled_config(), modules=LAZY)
    app = create_app(world.platform, composer=composer)
    async with app.router.lifespan_context(app):
        assert EVENTS[:3] == ["open:storage", "open:gate", "ready:MemoryStorage"]
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
            response = await http.post("/v2/commands/lazy.ping", json={},
                                       headers={"X-Test-Owner": "own_a"})
        assert response.status_code == 200 and response.json()["ok"] is True
    assert EVENTS[-2:] == ["close:gate", "close:storage"]


async def test_disabled_run_opens_nothing() -> None:
    """开关关着时 run() 什么都不打开。"""
    composer = Composer(V1Config(enabled=False))
    opened: list[str] = []

    @asynccontextmanager
    async def factory(config: ServerConfig) -> AsyncIterator[object]:
        opened.append("x")
        yield object()

    composer.add_resource("db", factory)
    composer.finish()
    async with composer.run():
        pass
    assert opened == []


def test_broken_backend_module_does_not_break_others(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """一个后端模块导入失败：别的后端照常可用；选它时报错并带出原因。"""
    (tmp_path / "zzbroken.py").write_text("raise ImportError('没装驱动 zzdriver')\n",
                                          encoding="utf-8")
    monkeypatch.setattr(backends, "__path__", [*backends.__path__, str(tmp_path)])
    monkeypatch.setattr(backends, "_OPENERS", dict(backends._OPENERS))
    monkeypatch.setattr(backends, "_BROKEN", {})
    monkeypatch.setattr(backends, "_discovered", False)
    monkeypatch.delitem(sys.modules, f"{backends.__name__}.zzbroken", raising=False)
    assert {"memory", "postgres"} <= set(backends.registered_backends())
    with pytest.raises(ConfigError, match="zzbroken") as info:
        backends.opener_for("zzbroken")
    assert isinstance(info.value.__cause__, ImportError)
    assert backends.opener_for("memory") is not None
