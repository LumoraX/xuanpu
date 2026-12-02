"""第一版只能单实例：同一数据目录上第二个组合好的应用起不来，本机找回口令也不能与服务同时跑。

用 ``server/composition/`` 下的全部真组合模块（缺的端口由 ``test_up_owner_real`` 补假实现），
第一个应用的生命周期开着时，再起第二个应用（或跑 ``reset_link``）必须抛 ``InstanceLockHeld``，
而不是两边都跑起来互相把对方在跑的派工当成干到一半重新排队。
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any

import pytest

from cli import main as cli_main
from cli.commands import _up_run
from cli.commands._up_init import ensure_initialized
from server import bootstrap
from server.composition import lane_modules
from server.kernel.config import load_config
from server.kernel.runtime.instance_guard import InstanceLockHeld

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from server.kernel.config import ServerConfig

MODULES = [*lane_modules(), "tests.cli.test_up_owner_real"]


def _config(tmp_path: Path) -> tuple[Path, ServerConfig]:
    """初始化一个数据目录并读出它的配置（第一版开着）。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    config = load_config(data_dir / "config.yaml", variables={})
    assert config.v1.enabled
    return data_dir, config


async def test_second_composed_app_refuses_to_start(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """第一个应用在跑：第二个应用的启动抛 ``InstanceLockHeld``，消息里有数据目录；第一个照常关掉。

    第二个在拿锁之前不碰库：不跑核心迁移，也不打开控制面（SQLite 控制面打开即迁 ``selfhost``），
    免得在拒绝之前就迁了正在跑的那个实例的库。
    """
    data_dir, config = _config(tmp_path)
    started: list[str] = []
    touched: list[str] = []
    migrate, stores = _up_run._migrate, bootstrap._stores

    async def counting_migrate(*args: Any, **kwargs: Any) -> None:
        """记一次核心迁移。"""
        touched.append("migrate")
        await migrate(*args, **kwargs)

    async def counting_stores(*args: Any, **kwargs: Any) -> Any:
        """记一次打开控制面。"""
        touched.append("stores")
        return await stores(*args, **kwargs)

    monkeypatch.setattr(_up_run, "_migrate", counting_migrate)
    monkeypatch.setattr(bootstrap, "_stores", counting_stores)

    async def drive_second(app: FastAPI, _: ServerConfig) -> None:
        """第二个应用：生命周期不该走到 yield。"""
        async with app.router.lifespan_context(app):
            started.append("second")

    async def drive_first(app: FastAPI, _: ServerConfig) -> None:
        """第一个应用开着时起第二个。"""
        async with app.router.lifespan_context(app):
            started.append("first")
            touched.clear()
            with pytest.raises(InstanceLockHeld, match=re.escape(str(data_dir))):
                await _up_run.serve(config, modules=MODULES, announce=lambda _: None,
                                    run_server=drive_second)
            assert touched == []

    assert await _up_run.serve(config, modules=MODULES, announce=lambda _: None,
                               run_server=drive_first) == 0
    assert started == ["first"]


async def test_reset_link_refuses_while_serving(tmp_path: Path) -> None:
    """服务开着时本机找回口令不另起一套组合根（它也会启动工作者），而是说清要先停服务。"""
    data_dir, config = _config(tmp_path)

    async def drive(app: FastAPI, _: ServerConfig) -> None:
        """服务开着时要找回链接。"""
        async with app.router.lifespan_context(app):
            with pytest.raises(InstanceLockHeld, match=re.escape(str(data_dir))):
                await _up_run.reset_link(config, "owner@example.com", modules=MODULES)

    assert await _up_run.serve(config, modules=MODULES, announce=lambda _: None,
                               run_server=drive) == 0


def test_migrate_refuses_while_serving(tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """有实例拿着单实例锁时 ``xuanpu migrate`` 拒绝、退出码 1、说清要先停服务，一张表都不迁。"""
    data_dir, config = _config(tmp_path)
    touched: list[str] = []

    async def no_migrate(_: ServerConfig) -> None:
        """不该走到迁移。"""
        touched.append("migrate")

    monkeypatch.setattr(cli_main, "_migrate_control_plane", no_migrate)
    monkeypatch.setattr(cli_main, "_migrate_core", no_migrate)
    guard = bootstrap.instance_guard(config)
    asyncio.run(guard.acquire())
    try:
        assert cli_main.main(["migrate", "--config", str(data_dir / "config.yaml")]) == 1
    finally:
        asyncio.run(guard.close())
    assert touched == []
    err = capsys.readouterr().err
    assert str(data_dir) in err and "先停" in err

    assert cli_main.main(["migrate", "--config", str(data_dir / "config.yaml")]) == 0
    assert touched == ["migrate", "migrate"]
