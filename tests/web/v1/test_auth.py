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

from tests.web.v1._mock_state import INVITE_TOKEN, SETUP_TOKEN
from tests.web.v1.mock_v2 import DEMO_PASSWORD, create_app

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

FIXTURES = Path(__file__).with_name("fixtures")
EMAIL = json.loads((FIXTURES / "me.json").read_text(encoding="utf-8"))["email"]
HEADERS = {"X-Requested-By": "xuanpu"}


def test_auth_behavior() -> None:
    """邮箱、Google、飞书三种登录；注册后去邮箱；邀请与开通链接；验证邮箱；找回与重设密码（令牌在片段里）；
    已登录跳首页；中英两种语言都没有组织后台式称呼。"""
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
    assert wrong.json()["error"]["code"] == "unauthenticated"
    assert (await client.get("/v2/me", headers=HEADERS)).status_code == 401
    ok = await client.post("/v2/auth/login", json={"email": EMAIL, "password": DEMO_PASSWORD}, headers=HEADERS)
    assert ok.status_code == 200
    assert "owner_id" in ok.json()
    me = await client.get("/v2/me", headers=HEADERS)
    assert me.status_code == 200
    assert me.json()["email"] == EMAIL


@pytest.mark.parametrize("provider", ["google", "feishu"])
async def test_oauth_button_on_mock(client: httpx.AsyncClient, provider: str) -> None:
    """页面上的「用 Google / 飞书登录」按钮（带着会话失效前的原路径）：POST start 拿 location，跟着走完，回到原路径且已登录。"""
    start = await client.post(f"/v2/auth/oauth/{provider}/start",
                              json={"intent": "login", "return_to": "/more/todos"}, headers=HEADERS)
    assert start.status_code == 200
    location = start.json()["location"]
    assert location.startswith(f"/v2/auth/oauth/{provider}/callback?")
    response = await client.get(location, follow_redirects=True)
    assert response.status_code == 200
    assert response.url.path == "/more/todos"
    assert [r.status_code for r in response.history] == [302]
    assert (await client.get("/v2/me", headers=HEADERS)).status_code == 200


async def test_setup_link_with_oauth_creates_an_owner(client: httpx.AsyncClient) -> None:
    """开通页的第三方登录：令牌只在 POST 体里，回调建新主人并登录；令牌用过就作废。"""
    body = {"intent": "login", "return_to": "/", "setup_token": SETUP_TOKEN}
    start = await client.post("/v2/auth/oauth/google/start", json=body, headers=HEADERS)
    assert SETUP_TOKEN not in start.json()["location"]
    await client.get(start.json()["location"])
    me = (await client.get("/v2/me", headers=HEADERS)).json()
    assert me["email"] != EMAIL
    signup = await client.post("/v2/auth/signup", json={
        "email": "late@example.com", "password": "long-enough-1", "setup_token": SETUP_TOKEN},
        headers=HEADERS)
    assert signup.status_code == 400


async def test_signup_verify_forgot_reset_on_mock(client: httpx.AsyncClient) -> None:
    """页面发的注册、验证、找回、重设请求体在假服务上的回应正是页面认的那几种。"""
    body = {"email": "new@example.com", "password": "long-enough-1", "display_name": "Lin",
            "locale": "zh-CN", "timezone": "Asia/Shanghai"}
    signup = await client.post("/v2/auth/signup", json=body, headers=HEADERS)
    assert (signup.status_code, signup.json()) == (202, {"status": "verification_sent"})
    again = await client.post("/v2/auth/signup", json=body, headers=HEADERS)
    assert again.status_code == 202, "an email already registered is not disclosed"
    bad = await client.post("/v2/auth/signup", json={**body, "email": "not-an-email"}, headers=HEADERS)
    assert (bad.status_code, bad.json()["error"]["code"]) == (400, "invalid_request")
    used = await client.post("/v2/auth/verify-email", json={"token": "used"}, headers=HEADERS)
    assert (used.status_code, used.json()["error"]["code"]) == (400, "invalid_request")
    for email in (EMAIL, "nobody@example.com"):
        forgot = await client.post("/v2/auth/password/forgot", json={"email": email}, headers=HEADERS)
        assert forgot.status_code == 202, email
    reset = await client.post("/v2/auth/password/reset",
                              json={"token": "tok-r", "password": "brand-new-pass"}, headers=HEADERS)
    assert (reset.status_code, reset.json()["error"]["code"]) == (400, "invalid_request")
    login = await client.post("/v2/auth/login", json={"email": "new@example.com", "password": "long-enough-1"}, headers=HEADERS)
    assert login.status_code == 200


async def test_signup_with_invite_token_on_mock(client: httpx.AsyncClient) -> None:
    """邀请链接页发的注册（带 setup_token）：201 并登录，/v2/me 是新主人。"""
    signup = await client.post("/v2/auth/signup", json={
        "email": "friend@example.com", "password": "long-enough-1", "setup_token": INVITE_TOKEN},
        headers=HEADERS)
    assert signup.status_code == 201
    assert (await client.get("/v2/me", headers=HEADERS)).json()["email"] == "friend@example.com"


@pytest.mark.parametrize("path", ["/setup", "/signup", "/verify-email", "/reset-password"])
async def test_link_pages_are_served_with_anti_embed_headers(client: httpx.AsyncClient,
                                                             path: str) -> None:
    """邮件与开通链接落的页面由假服务托管：真的主壳页面，带防嵌入头（片段不会发到服务端）。"""
    response = await client.get(path)
    assert response.status_code == 200
    assert 'id="xv1-page"' in response.text
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
