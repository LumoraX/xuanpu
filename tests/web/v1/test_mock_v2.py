"""假服务：按 W0b 第 9 节实现全部 /v2 路径，登录、发消息、翻页、事件流、命令与撤回、托管主壳。

全部经 ``httpx.ASGITransport`` 调用，不监听端口。ASGITransport 会等应用把响应写完才交回，
所以事件流的用例给假服务开「空闲即收」（``stream_idle_exit``），每次等待都套 ``anyio.fail_after``。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import pytest
from starlette.routing import Route

from tests.web.v1.mock_v2 import DEMO_PASSWORD, create_app

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from starlette.applications import Starlette

CONTRACTS = (Path(__file__).resolve().parents[3]
             / "docs/superpowers/specs/2026-11-30-w0-contracts.md")
FIXTURES = Path(__file__).with_name("fixtures")
SHELL_HTML = "<!doctype html><html><body><div id=\"xv1-page\"></div></body></html>"
EMAIL = json.loads((FIXTURES / "me.json").read_text(encoding="utf-8"))["email"]


def _contract_paths() -> set[tuple[str, str]]:
    """从 W0b 第 9 节的表格里抽出全部「方法 路径」，路径参数归一成 ``{}``。"""
    text = CONTRACTS.read_text(encoding="utf-8")
    section = text.split("## 9. 第一版 HTTP 接口表", 1)[1].split("\n## ", 1)[0]
    found: set[tuple[str, str]] = set()
    for span in re.findall(r"`([^`]+)`", section):
        match = re.match(r"(GET|POST|PUT|PATCH|DELETE) (/v2/[^\s?`]*)", span)
        if match:
            found.add((match.group(1), re.sub(r"\{[^}]*\}", "{}", match.group(2))))
    return found


def _mock_paths(app: Starlette) -> set[tuple[str, str]]:
    """假服务登记的「方法 路径模板」，路径参数同样归一成 ``{}``。"""
    found: set[tuple[str, str]] = set()
    for route in app.routes:
        if isinstance(route, Route) and route.methods:
            for method in route.methods - {"HEAD"}:
                found.add((method, re.sub(r"\{[^}]*\}", "{}", route.path)))
    return found


@pytest.fixture
def app(tmp_path: Path) -> Starlette:
    """一份快节奏的假服务：主壳页面在临时目录里，流空闲 0.3 秒即收；静态目录外放一份不该被读到的文件。"""
    static = tmp_path / "static"
    (static / "v1").mkdir(parents=True)
    (static / "v1" / "index.html").write_text(SHELL_HTML, encoding="utf-8")
    (static / "v1" / "probe.js").write_text("// probe\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    return create_app(static_dir=static, ack_delay=0.05, reply_delay=0.1, messages=2000,
                      keepalive=0.1, stream_idle_exit=0.3)


@pytest.fixture
async def client(app: Starlette) -> AsyncIterator[httpx.AsyncClient]:
    """没登录的客户端。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
        yield http


async def _login(client: httpx.AsyncClient) -> None:
    """用演示账号登录。"""
    response = await client.post("/v2/auth/login", json={"email": EMAIL, "password": DEMO_PASSWORD})
    assert response.status_code == 200, response.text


def _multipart(fields: dict[str, str]) -> list[tuple[str, tuple[None, str]]]:
    """把普通字段写成 multipart 部件（页面用 ``FormData`` 发，总是 multipart）。"""
    return [(key, (None, value)) for key, value in fields.items()]


def _frames(body: str) -> list[dict[str, Any]]:
    """把 SSE 正文拆成帧：``{"id", "event", "data"}``，注释行记成 ``{"comment": ...}``。"""
    frames: list[dict[str, Any]] = []
    for block in body.split("\n\n"):
        if not block.strip():
            continue
        if block.startswith(":"):
            frames.append({"comment": block[1:].strip()})
            continue
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        frames.append({"id": int(fields["id"]), "event": fields["event"],
                       "data": json.loads(fields["data"])})
    return frames


async def _stream(client: httpx.AsyncClient, url: str, **headers: str) -> list[dict[str, Any]]:
    """读一条事件流直到假服务空闲收口。"""
    with anyio.fail_after(5):
        response = await client.get(url, headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    return _frames(response.text)


def test_mock_covers_every_v2_path(app: Starlette) -> None:
    """W0b 第 9 节表里的每一条「方法 路径」假服务都有，少一条即失败。"""
    contract = _contract_paths()
    assert len(contract) >= 47, sorted(contract)  # 第 9 节冻结时共 47 条；抽少了别让用例空过
    missing = contract - _mock_paths(app)
    assert not missing, sorted(missing)


async def test_unauthenticated_is_401_and_login_gives_me(client: httpx.AsyncClient) -> None:
    """没登录 401（错误信封）；口令不对 401；登录后 ``GET /v2/me`` 形状对。"""
    response = await client.get("/v2/me")
    assert response.status_code == 401
    assert set(response.json()["error"]) == {"code", "message"}
    wrong = await client.post("/v2/auth/login", json={"email": EMAIL, "password": "nope"})
    assert wrong.status_code == 401
    await _login(client)
    me = (await client.get("/v2/me")).json()
    assert set(me) == {"owner_id", "email", "display_name", "locale", "timezone",
                       "model_configured", "login_methods", "preferences"}
    assert me["email"] == EMAIL
    prefs = await client.put("/v2/me/preferences", json={"tianyan": True})
    assert prefs.json()["preferences"]["tianyan"] is True
    assert (await client.post("/v2/auth/logout")).status_code == 204
    assert (await client.get("/v2/me")).status_code == 401


async def test_signup_and_password_recovery(client: httpx.AsyncClient) -> None:
    """注册 202；找回口令总是 202；验证邮箱与重置口令 200；注册的账号能登录。"""
    signup = await client.post("/v2/auth/signup", json={
        "email": "new@example.com", "password": "long-enough-1", "display_name": "Ada",
        "locale": "en"})
    assert signup.status_code == 202 and signup.json() == {"status": "verification_sent"}
    assert (await client.post("/v2/auth/password/forgot",
                              json={"email": "nobody@example.com"})).status_code == 202
    assert (await client.post("/v2/auth/verify-email", json={"token": "t-1"})).status_code == 200
    assert (await client.post("/v2/auth/password/reset",
                              json={"token": "t-2", "password": "another-long-1"})).status_code == 200
    login = await client.post("/v2/auth/login",
                              json={"email": "new@example.com", "password": "long-enough-1"})
    assert login.status_code == 200
    me = (await client.get("/v2/me")).json()
    assert me["display_name"] == "Ada" and me["locale"] == "en"


async def test_oauth_start_and_callback_log_in(client: httpx.AsyncClient) -> None:
    """OAuth：start 302 到自己的 callback，callback 设会话并 302 回 ``return_to``。"""
    start = await client.get("/v2/auth/oauth/feishu/start",
                             params={"intent": "login", "return_to": "/me/usage"})
    assert start.status_code == 302
    location = start.headers["location"]
    assert location.startswith("/v2/auth/oauth/feishu/callback")
    callback = await client.get(location)
    assert callback.status_code == 302 and callback.headers["location"] == "/me/usage"
    assert (await client.get("/v2/me")).status_code == 200
    assert (await client.get("/v2/auth/oauth/myspace/start")).status_code == 404


async def test_message_working_then_reply_and_same_receipt(client: httpx.AsyncClient) -> None:
    """发消息先回 ``working`` 与服务端写好的回执；随后流里来 ``ReplySent``；同 request_id 回同一回执。"""
    await _login(client)
    before = (await client.get("/v2/stage")).json()["last_seq"]
    form = {"request_id": "req-1", "text": "帮我订周五晚上两个人的餐厅"}
    with anyio.fail_after(5):
        first = await client.post("/v2/conversation/messages", files=_multipart(form))
    receipt = first.json()
    assert first.status_code == 200, first.text
    assert receipt["state"] == "working"
    assert receipt["owner_message"]["text"] == form["text"]
    assert receipt["reply"]["role"] == "butler" and receipt["reply"]["text"]
    with anyio.fail_after(5):
        again = await client.post("/v2/conversation/messages", files=_multipart(form))
    assert again.json() == receipt
    frames = [f for f in await _stream(client, f"/v2/stream?after_seq={before}") if "event" in f]
    replies = [f for f in frames if f["event"] == "steward.ReplySent"]
    assert len(replies) == 1
    assert replies[0]["data"]["payload"]["reply_to"] == receipt["owner_message"]["id"]
    assert "steward.CommissionClosed" in [f["event"] for f in frames]
    latest = (await client.get("/v2/conversation/messages", params={"limit": 5})).json()
    ids = [m["id"] for m in latest["messages"]]
    assert receipt["owner_message"]["id"] in ids
    assert replies[0]["data"]["payload"]["message_id"] in ids
    final = next(m for m in latest["messages"]
                 if m["id"] == replies[0]["data"]["payload"]["message_id"])
    assert [c["kind"] for c in final["cards"]] == ["result"]


async def test_message_rejects_missing_request_id_and_too_many_files(
        client: httpx.AsyncClient) -> None:
    """没有 request_id 400；超过 8 个文件 422。"""
    await _login(client)
    missing = await client.post("/v2/conversation/messages", files=_multipart({"text": "hi"}))
    assert missing.status_code == 400
    assert missing.json()["error"]["message"] == "request_id is required"
    urlencoded = await client.post("/v2/conversation/messages",
                                   data={"request_id": "req-8", "text": "hi"})
    assert urlencoded.status_code == 400
    files = [("files", (f"f{i}.txt", b"x", "text/plain")) for i in range(9)]
    many = await client.post("/v2/conversation/messages",
                             data={"request_id": "req-9", "text": "看看"}, files=files)
    assert many.status_code == 422 and many.json()["error"]["code"] == "too_many_files"


async def test_history_pages_through_2000_without_duplicates(client: httpx.AsyncClient) -> None:
    """2000 条历史：从最新一页往上逐页取完，条数一致、无重复、旧→新有序；搜索能找到最早那条。"""
    await _login(client)
    page = (await client.get("/v2/conversation/messages", params={"limit": 50})).json()
    collected = list(page["messages"])
    while page["has_more"]:
        oldest = page["messages"][0]["id"]
        page = (await client.get("/v2/conversation/messages",
                                 params={"before": oldest, "limit": 50})).json()
        collected = page["messages"] + collected
    ids = [m["id"] for m in collected]
    assert len(ids) == 2000 and len(set(ids)) == 2000
    stamps = [m["at"] for m in collected]
    assert stamps == sorted(stamps)
    seed = json.loads((FIXTURES / "messages-seed.json").read_text(encoding="utf-8"))
    needle = seed["early"][0]
    found = (await client.get("/v2/conversation/search", params={"q": needle["text"][:6]})).json()
    assert needle["id"] in [m["id"] for m in found["messages"]]
    unknown = await client.get("/v2/conversation/messages", params={"before": "m-nope"})
    assert unknown.status_code == 404


async def test_stream_resumes_after_seq_without_duplicates(client: httpx.AsyncClient) -> None:
    """流：从头读全部夹具事件；带 ``after_seq`` 或 ``Last-Event-ID`` 续读不重；空闲时有保活。"""
    await _login(client)
    everything = await _stream(client, "/v2/stream?after_seq=0")
    events = [f for f in everything if "event" in f]
    seqs = [f["id"] for f in events]
    assert seqs == sorted(set(seqs)) and len(seqs) >= 10
    assert all(f["data"]["seq"] == f["id"] and f["data"]["type"] == f["event"] for f in events)
    assert {"comment": "keepalive"} in everything
    resumed = [f["id"] for f in await _stream(client, f"/v2/stream?after_seq={seqs[4]}")
               if "event" in f]
    assert resumed == seqs[5:]
    by_header = [f["id"] for f in await _stream(client, "/v2/stream?after_seq=2",
                                                **{"Last-Event-ID": str(seqs[6])}) if "event" in f]
    assert by_header == seqs[7:]
    assert (await client.get("/v2/stream?after_seq=abc")).status_code == 400


async def test_command_undo_roundtrip(client: httpx.AsyncClient) -> None:
    """命令带撤回句柄，撤回回 ok 并把新建的待办拿掉；outward 停在门前给 decision_id；忘掉不带撤回。"""
    await _login(client)
    created = (await client.post("/v2/commands/agenda.create_todo",
                                 json={"title": "买猫粮", "priority": "normal"},
                                 headers={"Idempotency-Key": "k-1"})).json()
    assert created["ok"] is True and created["decision_id"] is None
    undo_id = created["undo"]["undo_id"]
    todos = (await client.get("/v2/queries/agenda.todos")).json()["data"]["todos"]
    assert "买猫粮" in [t["title"] for t in todos]
    undone = await client.post(f"/v2/undo/{undo_id}")
    assert undone.status_code == 200 and undone.json()["ok"] is True
    todos = (await client.get("/v2/queries/agenda.todos")).json()["data"]["todos"]
    assert "买猫粮" not in [t["title"] for t in todos]
    assert (await client.post(f"/v2/undo/{undo_id}")).status_code == 409
    assert (await client.post("/v2/undo/u-nope")).status_code == 404
    outward = (await client.post("/v2/commands/people.send_outward_email", json={
        "to": "ct-1", "subject": "讲座", "body": "王老师您好"})).json()
    assert outward["ok"] is False and outward["decision_id"] and outward["undo"] is None
    pending = (await client.get("/v2/decisions")).json()["decisions"]
    assert outward["decision_id"] in [d["decision_id"] for d in pending]
    decided = await client.post(f"/v2/decisions/{outward['decision_id']}", json={"approved": True})
    assert decided.json()["ok"] is True
    forget = (await client.post("/v2/commands/files.forget", json={"file_id": "file-501"})).json()
    assert forget["ok"] is True and forget["undo"] is None
    assert (await client.post("/v2/commands/agenda.create_todo", json={})).status_code == 422
    assert (await client.post("/v2/commands/nope.do", json={})).status_code == 404
    records = (await client.get("/v2/records", params={"limit": 2})).json()
    assert len(records["records"]) == 2 and records["next_after"] == records["records"][-1]["id"]


async def test_forms_follow_locale_and_multipart(client: httpx.AsyncClient) -> None:
    """表单按语言回两份；含文件字段的命令收 multipart；不支持的语言 400。"""
    await _login(client)
    zh = (await client.get("/v2/forms", params={"locale": "zh"})).json()["forms"]
    en = (await client.get("/v2/forms", params={"locale": "en"})).json()["forms"]
    assert [f["command"] for f in zh] == [f["command"] for f in en]
    assert zh[0]["title"] != en[0]["title"]
    assert (await client.get("/v2/forms", params={"locale": "fr"})).status_code == 400
    upload = await client.post("/v2/commands/files.upload", data={"note": "体检"},
                               files={"file": ("a.txt", b"hello", "text/plain")})
    body = upload.json()
    assert body["ok"] is True and body["undo"] is not None
    stored = await client.get(f"/v2/files/{body['data']['file']['id']}")
    assert stored.content == b"hello"


async def test_settings_endpoints(client: httpx.AsyncClient) -> None:
    """魂、名字、用量上限、模型密钥（不回显）、连接、记忆、通知设置、成果与导出。"""
    await _login(client)
    soul = (await client.put("/v2/soul", json={"text": "说话简短"})).json()
    assert soul["is_default"] is False and soul["undo"]
    negative = await client.put("/v2/usage/cap", json={"amount": -1, "unit": "usd"})
    assert negative.status_code == 422
    cap = (await client.put("/v2/usage/cap", json={"amount": 30, "unit": "usd"})).json()
    assert cap["cap"]["amount"] == "30" and cap["undo"]
    removed = (await client.put("/v2/usage/cap", json={"amount": None})).json()
    assert removed["cap"] == {"amount": None, "unit": None, "near_ratio": None}
    assert (await client.get("/v2/usage")).json()["cap"] is None
    assert "cost" not in (await client.get("/v2/usage", params={"month": "2026-01"})).json()["totals"]
    bad = await client.put("/v2/models/key", json={"provider": "openai", "api_key": "nope"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "key_invalid"
    secret = "sk-test-0123456789abcd"
    key = await client.put("/v2/models/key", json={"provider": "openai", "api_key": secret})
    assert key.status_code == 200 and secret not in key.text and key.json()["configured"]
    assert secret not in (await client.get("/v2/models/provider")).text
    assert (await client.get("/v2/me")).json()["model_configured"] is True
    start = (await client.post("/v2/connections/google/start")).json()
    assert start["redirect_url"].startswith("/v2/connections/google/callback")
    memory = (await client.get("/v2/memory", params={"q": "高铁"})).json()["assertions"]
    patched = await client.patch(f"/v2/memory/{memory[0]['id']}", json={"state": "retracted"})
    assert patched.json()["ok"] is True
    settings = await client.put("/v2/notifications/settings", json={"daily_limit": 2})
    assert settings.json()["daily_limit"] == 2
    artifact = (await client.get("/v2/artifacts/art-301")).json()
    first = await client.get(f"/v2/files/{artifact['file_id']}", params={"version": 1})
    assert first.status_code == 200 and "attachment" in first.headers["content-disposition"]
    export = (await client.post("/v2/me/export")).json()
    assert (await client.get(f"/v2/me/export/{export['export_id']}")).json()["state"] in {
        "pending", "ready"}


async def test_mock_config_changes_delays(app: Starlette, client: httpx.AsyncClient) -> None:
    """``/__mock/config`` 运行时改延迟；不认识的键 400。"""
    response = await client.post("/__mock/config", json={"ack_delay": 0.0, "reply_delay": 0.0})
    assert response.status_code == 200 and response.json()["ack_delay"] == 0.0
    assert (await client.post("/__mock/config", json={"speed": 9})).status_code == 400
    await client.post("/__mock/config", json={"overview": "unavailable"})
    await _login(client)
    overview = (await client.get("/v2/overview")).json()
    assert overview["unavailable"] == ["notifications"]


async def test_shell_html_has_anti_embedding_headers(client: httpx.AsyncClient) -> None:
    """``/me/usage`` 等主壳路由回 ``v1/index.html`` 且带防嵌入头；``/assets`` 读静态目录。"""
    for path in ("/", "/login", "/signup", "/more/todos", "/me/usage"):
        response = await client.get(path)
        assert response.status_code == 200, path
        assert response.text == SHELL_HTML
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    asset = await client.get("/assets/v1/probe.js")
    assert asset.status_code == 200 and asset.text == "// probe\n"
    outside = await client.get("/assets/%2e%2e/secret.txt")  # 越出静态目录读上一层
    assert outside.status_code == 404
