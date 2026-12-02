"""``/v2/notifications`` 三条接口与概览「通知」块的接线测试（验收 3、11、12）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

from server.api import create_app
from server.composition import compose_all
from server.kernel.clock import WallClock
from server.kernel.commands import CommandBus
from server.kernel.notify.ports import Notification, Notifier
from tests.fakes.scope import scope_for
from tests.server.notify.conftest import START
from tests.server.test_v1_wiring import config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

MODULES = ["server.composition.notify", "tests.fakes.composition_filler"]
OWNER_A = {"X-Test-Owner": "own_a"}
OWNER_B = {"X-Test-Owner": "own_b"}
DAYTIME = {WallClock: lambda: START}
"""组合根的钟钉在主人当地白天（上海 10:00），不随跑用例的钟点落进静默时段。"""


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关开着的应用，本线真组合模块，其余补假实现。"""
    composer = compose_all(config(), modules=MODULES, overrides=DAYTIME)
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


def _notifier(http: httpx.AsyncClient) -> Notifier:
    """组合根里的通知线。"""
    return cast("Notifier", http.composer.port(Notifier))  # type: ignore[attr-defined]


async def test_get_defaults(client: httpx.AsyncClient) -> None:
    """默认形状：空列表、默认设置、还剩 3 次、没配发信。"""
    got = await client.get("/v2/notifications", headers=OWNER_A)
    assert got.status_code == 200, got.text
    body = got.json()
    assert (body["items"], body["next_after"], body["remaining_today"],
            body["email_available"]) == ([], None, 3, False)
    assert body["settings"]["brief_time"] == "08:00"
    settings = await client.get("/v2/notifications/settings", headers=OWNER_A)
    assert settings.json() == body["settings"]


async def test_put_then_get_and_undo(client: httpx.AsyncClient) -> None:
    """验收 3：PUT 07:30 → 200 带撤回句柄，GET 回 07:30。"""
    put = await client.put("/v2/notifications/settings", headers=OWNER_A,
                           json={"brief_time": "07:30"})
    assert put.status_code == 200, put.text
    assert put.json()["brief_time"] == "07:30" and put.json()["undo"]["undo_id"]
    got = await client.get("/v2/notifications/settings", headers=OWNER_A)
    assert got.json()["brief_time"] == "07:30"
    assert set(put.json()) - {"undo"} == set(got.json())


@pytest.mark.parametrize("bad", [{"daily_limit": 21}, {"brief_time": "25:00"},
                                 {"nope": 1}, {}])
async def test_put_invalid_is_422(client: httpx.AsyncClient, bad: dict[str, Any]) -> None:
    """验收 11：越界、格式不对、多余字段、什么都没给 → 422。"""
    put = await client.put("/v2/notifications/settings", headers=OWNER_A, json=bad)
    assert put.status_code == 422, put.text


async def test_put_self_message_without_connection_is_409(client: httpx.AsyncClient) -> None:
    """没连飞书却要打开：409 self_message_unavailable。"""
    put = await client.put("/v2/notifications/settings", headers=OWNER_A,
                           json={"self_message_enabled": True})
    assert put.status_code == 409
    assert put.json()["error"]["code"] == "self_message_unavailable"


async def test_list_and_isolation(client: httpx.AsyncClient) -> None:
    """验收 12：A 的通知 A 列得到、B 列不到；unread 与 limit 生效。"""
    notifier = _notifier(client)
    for title in ("一", "二"):
        await notifier.notify(scope_for("own_a"), Notification(
            "concern", "interrupt", title, "正文", None, True))
    page = (await client.get("/v2/notifications?limit=1&unread=true", headers=OWNER_A)).json()
    assert len(page["items"]) == 1 and page["next_after"] is not None
    rest = (await client.get(f"/v2/notifications?limit=1&after={page['next_after']}",
                             headers=OWNER_A)).json()
    assert len(rest["items"]) == 1
    assert page["remaining_today"] == 1
    other = (await client.get("/v2/notifications", headers=OWNER_B)).json()
    assert other["items"] == [] and other["remaining_today"] == 3


async def test_unauthenticated_is_rejected(client: httpx.AsyncClient) -> None:
    """不带主人：拒绝。"""
    got = await client.get("/v2/notifications")
    assert got.status_code in (401, 403)


async def test_overview_notifications_block_available() -> None:
    """本线在场：L3 订阅 notify.*，概览的通知块可用，发一条后能看到标题。"""
    modules = ["tests.server.notify.composition_l11_fakes", "server.composition.events",
               "server.composition.notify"]
    composer = compose_all(config(), modules=modules, overrides=DAYTIME)
    scope = scope_for("own_a")
    async with composer.run():
        bus = cast("CommandBus", composer.port(CommandBus))
        notifier = cast("Notifier", composer.port(Notifier))
        await notifier.notify(scope, Notification("concern", "interrupt", "撞车了", "正文",
                                                  None, True))
        for _ in range(200):
            view = await bus.query(scope, "experience.overview", {})
            if view["notifications"]:
                break
            await asyncio.sleep(0.02)
        assert "notifications" not in view.get("unavailable", [])
        assert [i["title"] for i in view["notifications"]] == ["撞车了"]
