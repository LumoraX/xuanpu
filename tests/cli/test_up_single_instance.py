"""第一版只能单实例：同一数据目录上第二个组合好的应用起不来，本机找回口令也不能与服务同时跑。

用 ``server/composition/`` 下的全部真组合模块（缺的端口由 ``test_up_owner_real`` 补假实现），
第一个应用的生命周期开着时，再起第二个应用（或跑 ``reset_link``）必须抛 ``InstanceLockHeld``，
而不是两边都跑起来互相把对方在跑的派工当成干到一半重新排队。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from cli.commands import _up_run
from cli.commands._up_init import ensure_initialized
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


async def test_second_composed_app_refuses_to_start(tmp_path: Path) -> None:
    """第一个应用在跑：第二个应用的启动抛 ``InstanceLockHeld``，消息里有数据目录；第一个照常关掉。"""
    data_dir, config = _config(tmp_path)
    started: list[str] = []

    async def drive_second(app: FastAPI, _: ServerConfig) -> None:
        """第二个应用：生命周期不该走到 yield。"""
        async with app.router.lifespan_context(app):
            started.append("second")

    async def drive_first(app: FastAPI, _: ServerConfig) -> None:
        """第一个应用开着时起第二个。"""
        async with app.router.lifespan_context(app):
            started.append("first")
            with pytest.raises(InstanceLockHeld, match=re.escape(str(data_dir))):
                await _up_run.serve(config, modules=MODULES, announce=lambda _: None,
                                    run_server=drive_second)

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
