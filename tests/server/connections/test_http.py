"""``/v2/connections`` 的五条接口：经真闸门与命令总线，对方是假 Google、假飞书、假 Brave。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import httpx

from server.api import create_app
from server.api.v2.connections import NONCE_COOKIE
from tests.fakes.scope import scope_for
from tests.server.connections.conftest import compose_v2, state_of

if TYPE_CHECKING:
    from tests.server.connections.conftest import Rig

A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}


def _landing(response: httpx.Response) -> dict[str, list[str]]:
    """303 跳回的界面路径与查询串。"""
    assert response.status_code == 303, response.text
    where = urlsplit(response.headers["location"])
    assert where.path == "/more/connections"
    return parse_qs(where.query)


def _exchanges(rig: Rig) -> int:
    """两家换令牌（授权码）的次数。"""
    forms = [*rig.google.forms, *rig.feishu.forms]
    return sum(1 for f in forms if f.get("grant_type") == "authorization_code")


async def _list(rig: Rig, headers: dict[str, str]) -> dict[str, Any]:
    """``GET /v2/connections``。"""
    response = await rig.http.get("/v2/connections", headers=headers)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


async def test_google_roundtrip_start_callback_list_delete(rig: Rig) -> None:
    """验收 1：start 给授权地址并设 Cookie，带 Cookie 回调 303 连上；列出能力；断开后空、撤销一次。"""
    started = await rig.http.post("/v2/connections/google/start", headers=A)
    assert started.status_code == 200 and started.json()["ok"] is True
    url = started.json()["data"]["authorize_url"]
    assert urlsplit(url).hostname == "accounts.google.com"
    cookie = started.headers["set-cookie"]
    assert cookie.startswith(f"{NONCE_COOKIE}=")
    for attr in ("HttpOnly", "Path=/v2/connections", "SameSite=lax", "Secure"):
        assert attr.lower() in cookie.lower(), attr
    back = await rig.http.get("/v2/connections/google/callback", headers=A,
                              params={"code": "code-1", "state": state_of(url)})
    query = _landing(back)
    assert query["status"] == ["connected"] and "ask_primary" not in query
    cid = query["connection"][0]
    assert NONCE_COOKIE not in rig.http.cookies  # 回调后清掉
    listing = await _list(rig, A)
    assert set(listing) == {"connections", "primary", "search"}
    [conn] = listing["connections"]
    assert conn["id"] == cid and conn["provider"] == "google" and conn["status"] == "active"
    enabled = {c["kind"] for c in conn["capabilities"] if c["enabled"]}
    assert enabled == {"calendar", "todo", "contact"}
    assert listing["primary"] == {"calendar": cid, "todo": cid, "contact": cid}
    gone = await rig.http.delete(f"/v2/connections/{cid}", headers=A)
    assert gone.status_code == 200 and gone.json()["ok"] is True
    assert gone.json()["data"]["revoked"] is True
    assert (await _list(rig, A))["connections"] == []
    assert [f["path"] for f in rig.google.forms].count("/revoke") == 1
    assert not any(p.startswith("/v1/admin") for p in rig.paths)
    assert all(p.startswith("/v2/connections") for p in rig.paths)


async def test_feishu_roundtrip(rig: Rig) -> None:
    """飞书：连上能发给自己；断开时对方没有撤销接口，如实说没撤、提示主人自己去移除。"""
    cid = await rig.connect("feishu")
    [conn] = (await _list(rig, A))["connections"]
    assert conn["provider"] == "feishu" and conn["account"]
    assert "self_message" in {c["kind"] for c in conn["capabilities"] if c["enabled"]}
    gone = (await rig.http.delete(f"/v2/connections/{cid}", headers=A)).json()
    assert gone["ok"] is True and gone["data"]["revoked"] is False
    assert "飞书" in gone["data"]["notice"]
    assert (await _list(rig, A))["connections"] == []


async def test_callback_error_admin_approval(rig: Rig) -> None:
    """对方回了错：按错误归成 admin_approval、denied、failed，一律不换令牌。"""
    cases = {"admin_policy_enforced": "admin_approval", "needs_admin_consent": "admin_approval",
             "access_denied": "denied", "server_error": "failed"}
    for error, reason in cases.items():
        back = await rig.http.get("/v2/connections/google/callback", headers=A,
                                  params={"error": error, "state": "whatever"})
        assert _landing(back) == {"status": ["error"], "reason": [reason]}
    back = await rig.http.get("/v2/connections/feishu/callback", headers=A)  # 什么都没带
    assert _landing(back) == {"status": ["error"], "reason": ["failed"]}
    assert _exchanges(rig) == 0
    assert (await rig.http.get("/v2/connections/other/callback", headers=A)).status_code == 404


async def test_callback_wrong_cookie_rejected(rig: Rig) -> None:
    """换了浏览器（Cookie 不符或没有）：回调落到 expired，对方换令牌零次，也没有连接。"""
    started = await rig.http.post("/v2/connections/google/start", headers=A)
    state = state_of(started.json()["data"]["authorize_url"])
    rig.http.cookies.clear()
    rig.http.cookies.set(NONCE_COOKIE, "someone-elses-nonce", domain="xuanpu",
                         path="/v2/connections")
    back = await rig.http.get("/v2/connections/google/callback", headers=A,
                              params={"code": "code-1", "state": state})
    assert _landing(back) == {"status": ["error"], "reason": ["expired"]}
    rig.http.cookies.clear()
    started = await rig.http.post("/v2/connections/google/start", headers=A)
    rig.http.cookies.clear()
    back = await rig.http.get("/v2/connections/google/callback", headers=A, params={
        "code": "code-2", "state": state_of(started.json()["data"]["authorize_url"])})
    assert _landing(back) == {"status": ["error"], "reason": ["expired"]}
    assert _exchanges(rig) == 0
    assert (await _list(rig, A))["connections"] == []


async def test_other_owner_404_or_empty(rig: Rig) -> None:
    """验收 3：B 看不到 A 的连接与正本，删不掉、拿 A 的 state 也回调不上，A 的连接还在。"""
    cid = await rig.connect("google")
    started = await rig.http.post("/v2/connections/google/start", headers=A)
    state = state_of(started.json()["data"]["authorize_url"])
    listing = await _list(rig, B)
    assert listing["connections"] == []
    assert listing["primary"] == {"calendar": None, "todo": None, "contact": None}
    assert (await rig.http.delete(f"/v2/connections/{cid}", headers=B)).status_code == 404
    put = await rig.http.put("/v2/connections/primary", headers=B,
                             json={"kind": "calendar", "connection_id": cid})
    assert put.status_code == 404
    back = await rig.http.get("/v2/connections/google/callback", headers=B,
                              params={"code": "code-b", "state": state})
    assert _landing(back) == {"status": ["error"], "reason": ["expired"]}
    assert [c["id"] for c in (await _list(rig, A))["connections"]] == [cid]
    assert _exchanges(rig) == 1  # 只有 A 自己那一次


async def test_put_primary(rig: Rig) -> None:
    """改正本：改成另一家、改回玄圃自己的一份；多出字段、不认识的类 400。"""
    gid = await rig.connect("google")
    fid = await rig.connect("feishu")
    put = await rig.http.put("/v2/connections/primary", headers=A,
                             json={"kind": "todo", "connection_id": fid})
    assert put.status_code == 200 and put.json()["ok"] is True
    assert put.json()["undo"] is not None and put.json()["data"]["previous"] == gid
    assert (await _list(rig, A))["primary"]["todo"] == fid
    put = await rig.http.put("/v2/connections/primary", headers=A,
                             json={"kind": "todo", "connection_id": None})
    assert put.json()["ok"] is True and (await _list(rig, A))["primary"]["todo"] is None
    for bad in ({"kind": "todo", "connection_id": fid, "x": 1},
                {"kind": "mail", "connection_id": fid}, {"connection_id": fid}):
        response = await rig.http.put("/v2/connections/primary", headers=A, json=bad)
        assert response.status_code == 400, bad


async def test_search_start_endpoints(rig: Rig) -> None:
    """搜索两家的 start 直接生效；搜索密钥缺了或多字段 400；不认识的一家 404；总览里没有密钥。"""
    bad = [await rig.http.post("/v2/connections/search-key/start", headers=A),
           await rig.http.post("/v2/connections/search-key/start", headers=A, json={}),
           await rig.http.post("/v2/connections/search-key/start", headers=A,
                               json={"api_key": "brave-key", "provider": "x"}),
           await rig.http.post("/v2/connections/search-key/start", headers=A,
                               json={"api_key": 12})]
    assert [r.status_code for r in bad] == [400, 400, 400, 400]
    keyed = await rig.http.post("/v2/connections/search-key/start", headers=A,
                                json={"api_key": "brave-key"})
    assert keyed.status_code == 200 and keyed.json()["ok"] is True
    listing = await _list(rig, A)
    assert listing["search"]["provider"] == "search-key" and listing["search"]["enabled"]
    assert listing["search"]["key_connection_id"] is not None
    assert "brave-key" not in json.dumps(listing) and "brave-key" not in keyed.text
    model = await rig.http.post("/v2/connections/search-model/start", headers=A)
    assert model.status_code == 200 and model.json()["data"]["provider"] == "search-model"
    assert (await _list(rig, A))["search"]["provider"] == "search-model"
    assert (await rig.http.post("/v2/connections/other/start", headers=A)).status_code == 404
    assert NONCE_COOKIE not in rig.http.cookies  # 搜索不写浏览器绑定


async def test_google_start_with_capabilities(rig: Rig) -> None:
    """start 可带要加的能力（增量授权）；不认识的字段 400。"""
    await rig.connect("google")
    cid = await rig.connect("google", capabilities=["mail"])
    [conn] = (await _list(rig, A))["connections"]
    assert conn["id"] == cid
    assert "mail" in {c["kind"] for c in conn["capabilities"] if c["enabled"]}
    bad = await rig.http.post("/v2/connections/google/start", headers=A,
                              json={"capabilities": ["mail"], "x": 1})
    assert bad.status_code == 400


async def test_disabled_flag_404(world_opener: Any, local_sandboxes: Any) -> None:
    """开关关着：五条都 404。"""
    from server.kernel.storage.controlplane import InMemoryControlPlane

    opened = await world_opener(store=InMemoryControlPlane(), sandboxes=local_sandboxes())
    try:
        app = create_app(opened.platform, composer=compose_v2(None, enabled=False))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="https://xuanpu") as http:
            responses = [
                await http.get("/v2/connections", headers=A),
                await http.post("/v2/connections/google/start", headers=A),
                await http.get("/v2/connections/google/callback?code=c&state=s", headers=A),
                await http.delete("/v2/connections/con_x", headers=A),
                await http.put("/v2/connections/primary", headers=A,
                               json={"kind": "calendar", "connection_id": None})]
        assert [r.status_code for r in responses] == [404] * 5
    finally:
        await opened.platform.close()


async def test_callback_code_rejected_redirects_and_clears_cookie(rig: Rig) -> None:
    """对方拒绝换令牌（invalid_grant）：303 回「没连上」（expired），清掉 Cookie，不建连接。"""
    started = await rig.http.post("/v2/connections/google/start", headers=A)
    assert NONCE_COOKIE in rig.http.cookies
    rig.google.refresh_result = {"error": "invalid_grant"}
    back = await rig.http.get("/v2/connections/google/callback", headers=A, params={
        "code": "code-1", "state": state_of(started.json()["data"]["authorize_url"])})
    assert _landing(back) == {"status": ["error"], "reason": ["expired"]}
    assert NONCE_COOKIE not in rig.http.cookies
    assert _exchanges(rig) == 1  # 换了一次，被对方拒了
    assert (await _list(rig, A))["connections"] == []


async def test_callback_platform_error_redirects_and_clears_cookie(rig: Rig) -> None:
    """回调时对方不可用（PlatformError）：303 回 failed，同样清掉 Cookie。"""
    started = await rig.http.post("/v2/connections/google/start", headers=A)
    rig.google.fail_once("POST", "/token", 503)
    back = await rig.http.get("/v2/connections/google/callback", headers=A, params={
        "code": "code-1", "state": state_of(started.json()["data"]["authorize_url"])})
    assert _landing(back) == {"status": ["error"], "reason": ["failed"]}
    assert NONCE_COOKIE not in rig.http.cookies
    assert (await _list(rig, A))["connections"] == []


async def test_callback_error_consumes_attempt(rig: Rig) -> None:
    """对方回了 ``error``：这次尝试与它的校验串当场作废，之后拿同一个 state 带授权码回来也不换令牌。"""
    started = await rig.http.post("/v2/connections/google/start", headers=A)
    state = state_of(started.json()["data"]["authorize_url"])
    assert (await rig.storage.documents.query(
        scope_for("own_a"), "connections.oauth_attempt")).items
    back = await rig.http.get("/v2/connections/google/callback", headers=A,
                              params={"error": "access_denied", "state": state})
    assert _landing(back) == {"status": ["error"], "reason": ["denied"]}
    assert (await rig.storage.documents.query(
        scope_for("own_a"), "connections.oauth_attempt")).items == []
    assert [n for n in await rig.vault.names("own_a") if n.startswith("conn-att-")] == []
    again = await rig.http.get("/v2/connections/google/callback", headers=A,
                               params={"code": "code-late-zq8", "state": state})
    assert _landing(again) == {"status": ["error"], "reason": ["expired"]}
    assert _exchanges(rig) == 0

