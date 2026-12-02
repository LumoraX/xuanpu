"""``xuanpu up`` 接真主人线（L1）：打出的设置链接能被验收脚本取出令牌，并兑现成首位主人。

与 ``test_up.py`` 不同，这里用 ``server/composition/`` 下的全部真组合模块（含 L1 的 ``owner``）；
还没并进主干的线（L5 来源目录、L11 通知与事务邮件）的端口由本模块的 ``compose`` 补上假实现。
HTTP 经 ASGI 传输直调应用，不绑端口。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx

from cli.commands import _up_run
from cli.commands._up_init import ensure_initialized
from scripts.acceptance import selfhost_up
from server.composition import lane_modules
from server.kernel.config import load_config
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.notify.ports import Notifier, TransactionalMail
from tests.fakes.notify import FakeTransactionalMail, RecordingNotifier
from tests.fakes.sources import FakeSourceDirectory

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI

    from server.composition import Composer
    from server.kernel.config import ServerConfig


def compose(composer: Composer) -> None:
    """补上主干里还没有真实现的端口（真实现已交出的不覆盖）。"""
    stand_ins: dict[type[object], object] = {
        Notifier: RecordingNotifier(clock=lambda: datetime.now(UTC)),
        TransactionalMail: FakeTransactionalMail(),
        SourceDirectory: FakeSourceDirectory(),
    }
    for port_type, impl in stand_ins.items():
        if port_type not in composer.ports() and port_type not in composer.promised_ports():
            composer.provide(port_type, impl)


async def test_setup_link_from_real_owner_signs_up_first_owner(tmp_path: Path) -> None:
    """真组合：设置链接 → 验收脚本取令牌 → ``POST /v2/auth/signup`` 201 → ``GET /v2/me`` 认得会话。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    config = load_config(data_dir / "config.yaml", variables={})
    lines: list[str] = []
    results: dict[str, int] = {}

    async def drive(app: FastAPI, _: ServerConfig) -> None:
        """代替 uvicorn：生命周期里照验收脚本的方式注册，再读本人资料。"""
        async with app.router.lifespan_context(app):
            token = next(t for t in map(selfhost_up.parse_setup_token, lines) if t is not None)
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://127.0.0.1:8420") as http:
                signup = await http.post(
                    "/v2/auth/signup", headers=selfhost_up.WRITE_HEADERS,
                    json={"email": "owner@example.com", "password": "acceptance-pass-123",
                          "setup_token": token})
                results["signup"] = signup.status_code
                results["me"] = (await http.get("/v2/me")).status_code

    modules = [*lane_modules(), __name__]
    code = await _up_run.serve(config, modules=modules, announce=lines.append, run_server=drive)
    assert code == 0
    assert any(selfhost_up.LINK_PREFIX in line for line in lines), lines
    assert results == {"signup": 201, "me": 200}, results
