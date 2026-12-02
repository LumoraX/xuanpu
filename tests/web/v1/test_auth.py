"""注册与登录：在 Node 里跑真脚本的行为测试，加上页面发出的那几种请求在假服务上走通（验收第 11 条）。

行为测试（``auth_behavior.cjs``）断言页面发什么、怎么画；这里断言同样的地址与请求体在假服务上真的能登录，
两边用的是同一组地址与字段，页面与假服务的形状就钉在一起。全部经 ``httpx.ASGITransport``，不监听端口。
"""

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

FIXTURES = Path(__file__).with_name("fixtures")
EMAIL = json.loads((FIXTURES / "me.json").read_text(encoding="utf-8"))["email"]
HEADERS = {"X-Requested-By": "xuanpu-web"}


def test_auth_behavior() -> None:
    """邮箱、Google、飞书三种登录；注册后去邮箱；验证邮箱；找回与重设密码；已登录跳首页；中英两种语言都没有组织后台式称呼。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("auth_behavior.cjs"))],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "auth behavior passed" in result.stdout, result.stdout + result.stderr


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """一个没登录的客户端，对着默认假服务（托管真的主壳页面）。"""
    transport = httpx.ASGITransport(app=create_app(messages=10))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu.test") as http:
        yield http


async def test_email_login_on_mock(client: httpx.AsyncClient) -> None:
    """页面发的邮箱登录请求：错口令 401 信封，对了 200 并设会话，之后 /v2/me 可读。"""
    wrong = await client.post("/v2/auth/login", json={"email": EMAIL, "password": "nope-nope"}, headers=HEADERS)
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_credentials"
    assert (await client.get("/v2/me", headers=HEADERS)).status_code == 401
    ok = await client.post("/v2/auth/login", json={"email": EMAIL, "password": DEMO_PASSWORD}, headers=HEADERS)
    assert ok.status_code == 200
    assert "owner_id" in ok.json()
    me = await client.get("/v2/me", headers=HEADERS)
    assert me.status_code == 200
    assert me.json()["email"] == EMAIL


@pytest.mark.parametrize("provider", ["google", "feishu"])
async def test_oauth_link_on_mock(client: httpx.AsyncClient, provider: str) -> None:
    """页面上的「用 Google / 飞书登录」链接（带着会话失效前的原路径）：跟着跳转一路走完，回到原路径且已登录。"""
    href = f"/v2/auth/oauth/{provider}/start?intent=login&return_to=%2Fmore%2Ftodos"
    response = await client.get(href, follow_redirects=True)
    assert response.status_code == 200
    assert response.url.path == "/more/todos"
    assert [r.status_code for r in response.history] == [302, 302]
    assert response.history[0].headers["location"].startswith(f"/v2/auth/oauth/{provider}/callback?")
    assert (await client.get("/v2/me", headers=HEADERS)).status_code == 200


async def test_signup_verify_forgot_reset_on_mock(client: httpx.AsyncClient) -> None:
    """页面发的注册、验证、找回、重设请求体在假服务上的回应正是页面认的那几种。"""
    body = {"email": "new@example.com", "password": "long-enough-1", "display_name": "Lin",
            "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    signup = await client.post("/v2/auth/signup", json=body, headers=HEADERS)
    assert (signup.status_code, signup.json()) == (202, {"status": "verification_sent"})
    again = await client.post("/v2/auth/signup", json=body, headers=HEADERS)
    assert (again.status_code, again.json()["error"]["code"]) == (409, "email_taken")
    weak = await client.post("/v2/auth/signup", json={**body, "email": "w@example.com", "password": "short"}, headers=HEADERS)
    assert (weak.status_code, weak.json()["error"]["code"]) == (422, "weak_password")
    assert (await client.post("/v2/auth/verify-email", json={"token": "tok-1"}, headers=HEADERS)).status_code == 200
    expired = await client.post("/v2/auth/verify-email", json={"token": "expired"}, headers=HEADERS)
    assert (expired.status_code, expired.json()["error"]["code"]) == (410, "token_expired")
    for email in (EMAIL, "nobody@example.com"):
        forgot = await client.post("/v2/auth/password/forgot", json={"email": email}, headers=HEADERS)
        assert forgot.status_code == 202, email
    reset = await client.post("/v2/auth/password/reset", json={"token": "tok-r", "password": "brand-new-pass"}, headers=HEADERS)
    assert reset.status_code == 200
    login = await client.post("/v2/auth/login", json={"email": "new@example.com", "password": "long-enough-1"}, headers=HEADERS)
    assert login.status_code == 200
