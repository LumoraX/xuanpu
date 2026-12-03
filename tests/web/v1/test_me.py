"""「我」：在 Node 里跑八个设置页的真脚本行为测试；再把页面发的请求体原样发给照真接口形状做的假服务，确认它们被接受。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from tests.web.v1.mock_v2 import DEMO_PASSWORD, create_app

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

HERE = Path(__file__).parent
EMAIL = json.loads((HERE / "fixtures" / "me.json").read_text(encoding="utf-8"))["email"]


def test_me_behavior() -> None:
    """八页各自的方法、路径与请求体；密钥不留明文；注销邮箱不对按钮不可用；导出轮询；连接跳转与回调说明；记忆只当文字。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(HERE / "me_behavior.cjs")],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "me behavior passed" in result.stdout, result.stdout + result.stderr


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """登录了演示账号、带防跨站头的客户端（与页面一样）。"""
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver",
                                 headers={"X-Requested-By": "xuanpu"}) as http:
        login = await http.post("/v2/auth/login", json={"email": EMAIL, "password": DEMO_PASSWORD})
        assert login.status_code == 200, login.text
        yield http


async def test_page_bodies_are_accepted_by_the_mock(client: httpx.AsyncClient) -> None:
    """me_behavior.cjs 断言的请求体，发给假服务都办得成（形状照真接口）。"""
    soul = await client.put("/v2/soul", json={"text": "Be brief."})
    assert soul.status_code == 200 and soul.json()["undo"], soul.text
    reset = await client.post("/v2/commands/steward.reset_soul", json={"confirm": True})
    assert reset.json()["ok"] is True, reset.text
    for body in ({"name": "Pu"}, {"outward_mode": "always_as_butler"}):
        profile = await client.put("/v2/butler/profile", json=body)
        assert profile.status_code == 200, profile.text
    legacy = await client.put("/v2/butler/profile", json={"name": "Pu", "public_name": "Lin's assistant"})
    assert legacy.status_code == 400, "extra fields are refused like the real server"
    for body in ({"amount": 30, "unit": "usd"}, {"amount": 30, "unit": "usd", "near_ratio": 0.5},
                 {"amount": None, "unit": "usd"}):
        cap = await client.put("/v2/usage/cap", json=body)
        assert cap.status_code == 200, (body, cap.text)
    assert (await client.get("/v2/usage", params={"month": "2026-11"})).status_code == 200
    key = await client.put("/v2/models/key", json={"provider": "openai", "api_key": "sk-very-secret-key-7f3a9c"})
    assert key.status_code == 200 and "sk-very-secret" not in key.text, key.text
    bad = await client.put("/v2/models/key", json={"provider": "openai", "api_key": "nope"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "key_invalid"
    notify = await client.put("/v2/notifications/settings",
                              json={"quiet_start": "23:00", "daily_limit": 5, "email_enabled": False})
    assert notify.status_code == 200, notify.text


async def test_connection_and_memory_bodies_are_accepted_by_the_mock(client: httpx.AsyncClient) -> None:
    """连接与记忆：开始授权给 authorize_url（本站路径）；搜索两家；正本可设可清；记忆按 subject=self 列、改、证实、撤回、忘掉。"""
    start = (await client.post("/v2/connections/google/start")).json()
    assert start["ok"] and start["data"]["authorize_url"].startswith("/"), start
    assert (await client.post("/v2/connections/search-model/start")).json()["ok"]
    assert (await client.post("/v2/connections/search-key/start", json={"api_key": "k-123"})).json()["ok"]
    listing = (await client.get("/v2/connections")).json()
    feishu = next(c["id"] for c in listing["connections"] if c["provider"] == "feishu")
    for body in ({"kind": "todo", "connection_id": feishu}, {"kind": "calendar", "connection_id": None}):
        assert (await client.put("/v2/connections/primary", json=body)).json()["ok"], body
    gone = (await client.delete(f"/v2/connections/{feishu}")).json()
    assert gone["ok"] and gone["data"]["notice"]
    mine = (await client.get("/v2/memory", params={"subject": "self"})).json()["assertions"]
    assert mine and all(a["subject"] == "self" for a in mine)
    target = mine[0]["id"]
    for body in ({"state": "verified"}, {"value": "advisor"}, {"state": "retracted"}):
        assert (await client.patch(f"/v2/memory/{target}", json=body)).json()["ok"], body
    forgot = (await client.delete(f"/v2/memory/{target}")).json()
    assert forgot["ok"] and forgot["undo"] is None
