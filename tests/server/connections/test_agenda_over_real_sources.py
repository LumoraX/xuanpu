"""事务（L4）接在本线的真来源上：组合根里接上闸门、连接、事务，日程经真 Google 插件写进假 Google。

L4 自己的测试用 ``tests/fakes/sources.py``；这里换成本线交出的 ``SourceDirectory``，确认事务对
来源端口的用法（正本、写、改）在真实现上照样成立。L4 现在还没用上本线加的描述、时区与新建幂等键
（描述留在玄圃这边），这里不断言它们。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from server.composition import Composer, agenda, connections, gate, import_event_modules
from server.kernel.commands import CommandBus
from server.kernel.secrets import SecretVault
from tests.fakes import composition_filler
from tests.fakes.scope import scope_for
from tests.fakes.secrets import MemorySecretVault
from tests.plugins.connections.fake_brave import FakeBrave
from tests.plugins.connections.fake_feishu import FakeFeishu
from tests.plugins.connections.fake_google import FakeGoogle
from tests.server.connections.conftest import APP_SECRETS, routed, state_of, v2_config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

A = scope_for("own_a")
START = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)


async def _running(google: FakeGoogle) -> AsyncIterator[CommandBus]:
    """真闸门 + 连接 + 事务 + 补齐的假端口，开跑，交出命令总线。"""
    cfg = v2_config()
    composer = Composer(cfg.v1, server=cfg)
    import_event_modules()
    gate.compose(composer)
    connections.compose(composer, transport=routed(google, FakeFeishu(), FakeBrave()))
    agenda.compose(composer)
    composition_filler.compose(composer)
    composer.finish()
    vault = MemorySecretVault()
    for name, value in APP_SECRETS.items():
        await vault.put("platform", name, value, actor="test")
    composer.provide_platform(SecretVault, vault)
    async with composer.run():
        yield cast("CommandBus", composer.port(CommandBus))


async def _connect_google(bus: CommandBus) -> None:
    """经「更多」的两条命令连上 Google（没有浏览器绑定，只核对主人）。"""
    started = await bus.dispatch(A, "connections.connect", {"provider": "google"})
    assert started.ok, started.reason
    done = await bus.dispatch(A, "connections.complete", {
        "provider": "google", "code": "code-agenda-zq8",
        "state": state_of(started.data["authorize_url"])})
    assert done.ok, done.reason


def _posted_events(google: FakeGoogle) -> list[dict[str, Any]]:
    """发到 Google 日历的新建请求体。"""
    return [json.loads(r.content) for r in google.requests
            if r.method == "POST" and r.url.path.endswith("/events")]


async def test_agenda_event_lands_in_google() -> None:
    """事务建日程：以 Google 为正本写到对方，过闸、只有主人一人；改时间也写到对方。"""
    google = FakeGoogle()
    async for bus in _running(google):
        await _connect_google(bus)
        made = await bus.dispatch(A, "agenda.create_event", {
            "title": "跟老张对预算", "start": START.isoformat(),
            "end": (START + timedelta(hours=1)).isoformat(),
            "description": "带上第三季度的表", "timezone": "Asia/Shanghai"})
        assert made.ok, made.reason
        posted = _posted_events(google)
        assert len(posted) == 1
        assert "attendees" not in posted[0]
        events = list(google.box("a@x.com").events.values())
        assert [e["summary"] for e in events] == ["跟老张对预算"]
        moved = await bus.dispatch(A, "agenda.update_event", {
            "event_id": made.data["id"], "start": (START + timedelta(hours=2)).isoformat(),
            "end": (START + timedelta(hours=3)).isoformat()})
        assert moved.ok, moved.reason
        assert any(r.method == "PATCH" for r in google.requests)
