"""在进程内拉起今天的旧服务（内存控制面、脚本化模型），给旧管家适配器的用例与试跑脚本用。

复用 ``tests/server/conftest.py`` 的 ``open_world``（与旧管家用例同一套装配）：开启管家与追踪、
建一名员工，用 ``httpx.ASGITransport`` 接旧应用，不监听端口；模型每轮回一句固定的话。
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

LEGACY_REPLY = "好的，我记下了。"
"""脚本化模型每轮的回答。"""


@asynccontextmanager
async def legacy_app(tmp_path: Path, *, turns: int) -> AsyncIterator[httpx.AsyncBaseTransport]:
    """拉起旧服务，交回接着旧应用的传输层；模型脚本备够 ``turns`` 轮。"""
    from server.api.app import create_app
    from server.api.auth import caller
    from server.contexts.steward.butler.config import ButlerConfig
    from server.kernel.owner.identity.models import UserRecord
    from server.kernel.owner.tenancy import Principal
    from server.kernel.storage.controlplane import InMemoryControlPlane
    from server.kernel.telemetry.tracing.config import ExecutionTraceConfig
    from tests.server.conftest import Step, local_sandboxes, open_world

    world: Any = await open_world(tmp_path, store=InMemoryControlPlane(),
                                  sandboxes=local_sandboxes())
    try:
        platform = world.platform
        platform.runtimes._defaults = replace(  # noqa: SLF001 —— 与旧管家用例相同的测试装配
            platform.runtimes.defaults,
            execution_trace=ExecutionTraceConfig(enabled=True, tenants=("acme",)))
        platform.butler_config = ButlerConfig(enabled=True, tenants=("acme",))
        await platform.identity.store.create_user(UserRecord(
            tenant_id="acme", user_id="usr_eval", display_name="usr_eval", created_at=1.0))
        world.models.script(*[Step(text=LEGACY_REPLY) for _ in range(turns)])
        app = create_app(platform)
        app.dependency_overrides[caller] = lambda: Principal(
            role="tenant_member", tenant_id="acme", key_id=None, user_id="usr_eval")
        yield httpx.ASGITransport(app=app)
    finally:
        await world.platform.close()
