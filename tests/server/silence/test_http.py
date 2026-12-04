"""``GET|PUT /v2/silence/settings``（契约稿第 13.1 节）：形状、400、只看自己的、段关着 404。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from tests.server.silence.composed import composed

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}


async def _client(world: Any, *, on: bool = True) -> httpx.AsyncClient:
    """挂在应用上的客户端。"""
    composed_world = await composed(silence_on=on)
    app = create_app(world.platform, composer=composed_world.composer)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://xuanpu")


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """段开着的应用。"""
    async with await _client(world) as http:
        yield http


async def test_get_put_shapes(client: httpx.AsyncClient) -> None:
    """没改过取缺省；改了交回新设置与在等的件数。"""
    got = await client.get("/v2/silence/settings", headers=A)
    assert got.status_code == 200
    assert got.json() == {"enabled": True, "hours": 24, "updated_at": None}
    put = await client.put("/v2/silence/settings", headers=A, json={"hours": 4})
    assert put.status_code == 200, put.text
    body = put.json()
    assert body["ok"] is True
    assert {k: body["data"][k] for k in ("enabled", "hours", "pending_with_wait")} == {
        "enabled": True, "hours": 4, "pending_with_wait": 0}
    assert body["data"]["updated_at"] is not None
    assert (await client.get("/v2/silence/settings", headers=A)).json()["hours"] == 4
    assert (await client.get("/v2/silence/settings", headers=B)).json()["hours"] == 24


@pytest.mark.parametrize("hours", [0, 169])
async def test_hours_out_of_range_400(client: httpx.AsyncClient, hours: int) -> None:
    """时长越界回 400 的错误信封。"""
    put = await client.put("/v2/silence/settings", headers=A, json={"hours": hours})
    assert put.status_code == 400
    assert "error" in put.json()


async def test_off_404(world: Any) -> None:
    """段关着：两条都 404。"""
    async with await _client(world, on=False) as http:
        assert (await http.get("/v2/silence/settings", headers=A)).status_code == 404
        assert (await http.put("/v2/silence/settings", headers=A,
                               json={"hours": 4})).status_code == 404
