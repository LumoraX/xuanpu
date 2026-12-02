"""单人自托管验收第 3 条：第一版流程在 SQLite 模式下跑完，B 层 17 个子存储一次都没被调用（L2 设计稿第 6 节）。

SQLite 控制面下平台不起旧的后台循环（主动检查、提醒扫描与投递、旧任务执行器、工作动态配置），所以
连后台也是 0 次（L2 请求 1，I1 收紧）。

按生产的装配走：``open_platform`` 按 ``control_plane.backend=sqlite`` 打开 SQLite 控制面，组合根用全部
真组合模块（核心存储 ``v1.core.backend=sqlite``，与控制面同一个 ``xuanpu.db``）加 ``/v2`` 探针命令，
缺的端口补假实现；``create_app`` 的生命周期启动平台全部后台工作，``httpx.ASGITransport`` 驱动
``/v2``：先按 ``xuanpu up`` 的路子用 L1 的设置链接注册首位主人（会话 cookie），再走表单、命令（含存
文件）与查询，最后等过一轮后台间隔（``proactive_scan_seconds=1``）。
"""

from __future__ import annotations

import asyncio
import base64
from typing import TYPE_CHECKING

import httpx

from scripts.acceptance import selfhost_up
from server.api import create_app
from server.bootstrap import open_platform
from server.composition import compose_all, lane_modules
from server.kernel.config import ServerConfig
from server.kernel.owner.ports import OwnerBootstrap
from server.kernel.storage.controlplane.sqlite import SqliteControlPlane

if TYPE_CHECKING:
    from pathlib import Path

    from server.composition import Composer

KEY = base64.b64encode(b"k" * 32).decode()
BASE = "http://xuanpu"
WRITE = selfhost_up.WRITE_HEADERS
MODULES = [*lane_modules(), "tests.fakes.composition_probe", "tests.fakes.composition_filler"]
"""全部真组合模块、探针命令，最后补齐还没人实现的端口。"""

def _config(data_dir: Path) -> ServerConfig:
    """SQLite 控制面 + SQLite 核心存储（同一个库文件），第一版开着，旧功能全关（缺省）。"""
    return ServerConfig.model_validate({
        "data_dir": str(data_dir), "root_key_hash": "a" * 64, "public_url": BASE,
        "master_keys": {"k1": KEY}, "primary_master_key": "k1",
        "control_plane": {"backend": "sqlite"},
        "proactive_scan_seconds": 1,
        "v1": {"enabled": True,
               "core": {"backend": "sqlite", "sqlite_path": str(data_dir / "xuanpu.db")}}})


async def _sign_up(http: httpx.AsyncClient, composer: Composer) -> str:
    """用 L1 的设置链接注册首位主人，客户端留下 ``xp_session``；返回主人 id。"""
    link = await composer.port(OwnerBootstrap).setup_link()
    token = selfhost_up.parse_setup_token(f"{selfhost_up.LINK_PREFIX}{link}")
    signup = await http.post("/v2/auth/signup", headers=WRITE, json={
        "email": "owner@example.com", "password": "acceptance-pass-123", "setup_token": token})
    assert signup.status_code == 201, signup.text
    owner_id: str = signup.json()["owner_id"]
    return owner_id


async def _drive(http: httpx.AsyncClient, owner_id: str) -> None:
    """第一版的手动兜底流程：看表单、执行命令（普通与带文件的）、执行查询。"""
    forms = await http.get("/v2/forms")
    assert forms.status_code == 200, forms.text
    assert "probe.create_note" in {form["command"] for form in forms.json()["forms"]}
    note = await http.post("/v2/commands/probe.create_note", json={"text": "买菜"}, headers=WRITE)
    assert note.status_code == 200 and note.json()["ok"], note.text
    attached = await http.post("/v2/commands/probe.attach_file", headers=WRITE,
                               data={"title": "合同"},
                               files={"file": ("a.txt", b"hello", "text/plain")})
    assert attached.status_code == 200 and attached.json()["data"]["content"] == "hello", (
        attached.text)
    notes = await http.get("/v2/queries/probe.notes", params={"prefix": "买"})
    assert notes.status_code == 200 and notes.json()["data"] == {"owner": owner_id, "prefix": "买"}


async def _await_background() -> None:
    """等 1.5 秒：旧的后台循环若起了（主动检查每 1 秒一轮，提醒每秒一轮），这段时间里至少跑过一轮。"""
    await asyncio.sleep(1.5)


async def test_sqlite_mode_starts_no_legacy_loops(tmp_path: Path) -> None:
    """L2 请求 1：SQLite 控制面下平台不起旧的后台循环，启动加一轮间隔之后 B 层一次都没被调。"""
    config = _config(tmp_path)
    async with open_platform(config) as platform:
        control = platform.store
        assert isinstance(control, SqliteControlPlane)
        assert platform.legacy_background is False
        await platform.start()
        await _await_background()
        calls = dict(control.legacy_calls)
    assert calls == {}, f"B 层子存储被调用了：{sorted(calls.items())}"


async def test_v1_flow_never_touches_legacy_sub_stores(tmp_path: Path) -> None:
    """第一版流程加一轮后台间隔之后，B 层一次都没被调；文件确实落进了同一个 SQLite 库。"""
    config = _config(tmp_path)
    async with open_platform(config) as platform:
        control = platform.store
        assert isinstance(control, SqliteControlPlane)
        composer = compose_all(config, modules=MODULES)
        app = create_app(platform, composer=composer)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url=BASE) as http:
                await _drive(http, await _sign_up(http, composer))
            # 旧的后台循环在 SQLite 模式下不起：等过一轮间隔，B 层仍一次都没被调
            await _await_background()
        calls = dict(control.legacy_calls)
    assert calls == {}, f"B 层子存储被调用了：{sorted(calls.items())}"
    assert (tmp_path / "xuanpu.db").exists() and not (tmp_path / "core.db").exists()
