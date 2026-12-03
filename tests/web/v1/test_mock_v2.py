"""假服务：http-api.md 第一版接口与 W0b 第 9 节的全部 /v2 路径，形状照主干；登录、防跨站头、发消息、翻页、
事件流、命令与撤回、连接、通知、记忆、托管主壳。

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

from tests.web.v1._mock_state import INVITE_TOKEN, SETUP_TOKEN
from tests.web.v1.mock_v2 import DEMO_PASSWORD, create_app

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from starlette.applications import Starlette

CONTRACTS = (Path(__file__).resolve().parents[3]
             / "docs/superpowers/specs/2026-11-30-w0-contracts.md")
HTTP_API = Path(__file__).resolve().parents[3] / "docs/architecture/http-api.md"
FIXTURES = Path(__file__).with_name("fixtures")
CSRF = {"X-Requested-By": "xuanpu"}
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


def _http_api_paths() -> set[tuple[str, str]]:
    """从 http-api.md 的「第一版接口 /v2」与「第一版 /v2：主人与账号」两节抽出全部「方法 路径」。

    先去掉围栏代码块（里面的反引号会打乱配对）；路径参数与 ``owner.*`` 这类通配段都归一成 ``{}``。
    """
    text = HTTP_API.read_text(encoding="utf-8")
    rest = text[text.index("## 第一版接口 `/v2`"):]
    owner = rest.index("## 第一版 /v2：主人与账号")
    end = rest.find("\n## ", owner + 1)
    section = re.sub(r"```.*?```", "", rest if end < 0 else rest[:end], flags=re.S)
    found: set[tuple[str, str]] = set()
    for span in re.findall(r"`([^`]+)`", section):
        match = re.match(r"(GET|POST|PUT|PATCH|DELETE) (/v2/[^\s?`]*)", span)
        if match:
            path = re.sub(r"\{[^}]*\}|[^/]*\*[^/]*", "{}", match.group(2))
            found.add((match.group(1), path))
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


@pytest.mark.anyio
async def test_proposal_cards_apply_through_the_real_contracts(client: httpx.AsyncClient) -> None:
    """对话里有改魂、改名字两张提议卡；照卡上的提议调 PUT /v2/soul、PUT /v2/butler/profile 真改了。"""
    await _login(client)
    page = (await client.get("/v2/conversation/messages", params={"limit": 50})).json()
    cards = {c["kind"]: c for m in page["messages"] for c in m["cards"]}
    soul_card, profile_card = cards["soul_proposal"], cards["profile_proposal"]
    await client.put("/v2/soul", json={"text": soul_card["text"]})
    assert (await client.get("/v2/soul")).json()["text"] == soul_card["text"]
    body = {k: profile_card[k] for k in ("name", "outward_mode") if profile_card[k] is not None}
    changed = await client.put("/v2/butler/profile", json=body)
    assert changed.status_code == 200 and isinstance(changed.json()["undo"], list)
    profile = (await client.get("/v2/butler/profile")).json()
    assert all(profile[k] == v for k, v in body.items())
    outward = await client.put("/v2/butler/profile", json={"outward_mode": "always_as_owner"})
    assert outward.json()["outward_mode"] == "always_as_owner"
    for bad in ({}, {"outward_mode": "nope"}, {"name": ""}, {"name": "x", "extra": 1}):
        assert (await client.put("/v2/butler/profile", json=bad)).status_code == 400, bad

@pytest.fixture
async def client(app: Starlette) -> AsyncIterator[httpx.AsyncClient]:
    """没登录的客户端。"""
    transport = httpx.ASGITransport(app=app)
    # 页面的每个请求都带 X-Requested-By: xuanpu；测防跨站检查的用例显式改掉它
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver",
                                 headers=CSRF) as http:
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


def test_mock_covers_every_http_api_path(app: Starlette) -> None:
    """http-api.md 第一版两节表里的每一条「方法 路径」假服务都有（主干上有的，假服务一条不缺）。"""
    documented = _http_api_paths()
    assert len(documented) >= 39, sorted(documented)  # 2026-12 主干上共 39 条；抽少了别让用例空过
    missing = documented - _mock_paths(app)
    assert not missing, sorted(missing)


async def test_cookie_writes_without_requested_by_are_csrf_rejected(
        client: httpx.AsyncClient) -> None:
    """带会话 cookie 的写请求缺 ``X-Requested-By: xuanpu`` 一律 403 ``csrf_rejected``，先于会话检查；读不查。"""
    await _login(client)
    for wrong in ("", "xuanpu-web"):
        rejected = await client.put("/v2/me/preferences", json={"tianyan": True},
                                    headers={"X-Requested-By": wrong})
        assert rejected.status_code == 403, wrong
        assert rejected.json()["error"]["code"] == "csrf_rejected"
    assert (await client.get("/v2/me", headers={"X-Requested-By": ""})).status_code == 200
    oauth = await client.post("/v2/auth/oauth/google/start", json={},
                              headers={"X-Requested-By": ""})
    assert oauth.status_code == 403
    client.cookies.set("xp_session", "sess-stale")
    stale = await client.post("/v2/commands/agenda.create_todo", json={"title": "x"},
                              headers={"X-Requested-By": ""})
    assert stale.json()["error"]["code"] == "csrf_rejected", "checked before the session"
    assert (await client.post("/v2/commands/agenda.create_todo",
                              json={"title": "x"})).status_code == 401
    client.cookies.clear()
    login = await client.post("/v2/auth/login", json={"email": EMAIL, "password": DEMO_PASSWORD},
                              headers={"X-Requested-By": ""})
    assert login.status_code == 200, "no cookie yet: nothing to forge"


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
    assert all(set(m) == {"kind", "email", "verified"} for m in me["login_methods"])
    prefs = await client.put("/v2/me/preferences", json={"tianyan": True})
    assert prefs.json()["preferences"]["tianyan"] is True
    assert (await client.post("/v2/auth/logout")).status_code == 204
    assert (await client.get("/v2/me")).status_code == 401


def _token_of(link: str) -> str:
    """邮件链接里的令牌：只在 ``#token=`` 片段里，查询串里没有。"""
    url = httpx.URL(link)
    assert not url.query, link
    assert url.fragment.startswith("token="), link
    return url.fragment.removeprefix("token=")


async def test_signup_and_password_recovery(client: httpx.AsyncClient) -> None:
    """注册 202 并「发」验证信（令牌在片段里）；验证即登录；找回总是 202；重设后旧会话失效、新口令能登录。"""
    signup = await client.post("/v2/auth/signup", json={
        "email": "new@example.com", "password": "long-enough-1", "display_name": "Ada",
        "locale": "en"})
    assert signup.status_code == 202 and signup.json() == {"status": "verification_sent"}
    taken = await client.post("/v2/auth/signup", json={"email": EMAIL, "password": "long-enough-1"})
    assert taken.status_code == 202, "an existing email is not disclosed"
    weak = await client.post("/v2/auth/signup", json={"email": "w@example.com", "password": "short-pw"})
    assert (weak.status_code, weak.json()["error"]["code"]) == (400, "invalid_request")
    extra = await client.post("/v2/auth/signup", json={"email": "x@example.com",
                                                        "password": "long-enough-1", "x": 1})
    assert extra.status_code == 400
    mail = (await client.get("/__mock/outbox")).json()["mail"]
    verify_link = next(m["link"] for m in mail if m["to"] == "new@example.com")
    assert httpx.URL(verify_link).path == "/verify-email"
    bad = await client.post("/v2/auth/verify-email", json={"token": "nope"})
    assert (bad.status_code, bad.json()["error"]["code"]) == (400, "invalid_request")
    verified = await client.post("/v2/auth/verify-email", json={"token": _token_of(verify_link)})
    assert verified.status_code == 200 and "owner_id" in verified.json()
    me = (await client.get("/v2/me")).json()
    assert me["display_name"] == "Ada" and me["locale"] == "en"
    assert (await client.post("/v2/auth/password/forgot",
                              json={"email": "nobody@example.com"})).json() == {
        "status": "sent_if_registered"}
    await client.post("/v2/auth/password/forgot", json={"email": "new@example.com"})
    mail = (await client.get("/__mock/outbox")).json()["mail"]
    reset_link = [m["link"] for m in mail if m["purpose"] == "reset"][-1]
    assert httpx.URL(reset_link).path == "/reset-password"
    reset = await client.post("/v2/auth/password/reset",
                              json={"token": _token_of(reset_link), "password": "another-long-1"})
    assert (reset.status_code, reset.json()) == (200, {"ok": True})
    assert (await client.get("/v2/me")).status_code == 401, "all sessions end on reset"
    again = await client.post("/v2/auth/password/reset",
                              json={"token": _token_of(reset_link), "password": "another-long-2"})
    assert again.status_code == 400, "a reset link works once"
    login = await client.post("/v2/auth/login",
                              json={"email": "new@example.com", "password": "another-long-1"})
    assert login.status_code == 200


async def test_signup_with_setup_or_invite_token_logs_in(client: httpx.AsyncClient) -> None:
    """带开通或邀请令牌注册：201 并登录；令牌用一次就作废；无效令牌 400。"""
    body = {"email": "first@example.com", "password": "long-enough-1", "setup_token": SETUP_TOKEN}
    created = await client.post("/v2/auth/signup", json=body)
    assert created.status_code == 201 and "owner_id" in created.json()
    assert (await client.get("/v2/me")).json()["email"] == "first@example.com"
    reused = await client.post("/v2/auth/signup", json={**body, "email": "second@example.com"})
    assert (reused.status_code, reused.json()["error"]["code"]) == (400, "invalid_request")
    invited = await client.post("/v2/auth/signup", json={
        "email": "friend@example.com", "password": "long-enough-1", "setup_token": INVITE_TOKEN})
    assert invited.status_code == 201


async def test_oauth_start_and_callback_log_in(client: httpx.AsyncClient) -> None:
    """OAuth：GET start 302、POST start 回 ``{location}``，都写 ``xp_oauth``；callback 核对后设会话、302 回 ``return_to``。"""
    start = await client.get("/v2/auth/oauth/feishu/start",
                             params={"intent": "login", "return_to": "/me/usage"})
    assert start.status_code == 302 and "xp_oauth" in start.cookies
    location = start.headers["location"]
    assert location.startswith("/v2/auth/oauth/feishu/callback")
    callback = await client.get(location)
    assert callback.status_code == 302 and callback.headers["location"] == "/me/usage"
    assert (await client.get("/v2/me")).status_code == 200
    assert (await client.get("/v2/auth/oauth/myspace/start")).status_code == 404
    await client.post("/v2/auth/logout")
    posted = await client.post("/v2/auth/oauth/google/start",
                               json={"intent": "login", "return_to": "//evil.example/x"})
    assert posted.status_code == 200 and set(posted.json()) == {"location"}
    landed = await client.get(posted.json()["location"])
    assert landed.headers["location"] == "/", "an off-site return_to falls back to /"
    assert (await client.get("/v2/me")).status_code == 200
    replay = await client.get(posted.json()["location"])
    assert replay.status_code == 401, "a callback state works once"
    extra = await client.post("/v2/auth/oauth/google/start", json={"next": "/"})
    assert extra.status_code == 400
    await client.post("/v2/auth/logout")
    link = await client.post("/v2/auth/oauth/google/start", json={"intent": "link"})
    assert link.status_code == 401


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
    """魂、用量上限（金额是字符串，不合法 422 / 400）、模型密钥（不回显）、成果与文件。"""
    await _login(client)
    soul = (await client.put("/v2/soul", json={"text": "说话简短"})).json()
    assert soul["is_default"] is False and soul["undo"]
    for bad_cap, status in (({"amount": -1, "unit": "usd"}, 422),
                            ({"amount": 5, "near_ratio": 1.5}, 422),
                            ({"amount": "x"}, 400), ({"amount": 5, "unit": "eur"}, 400),
                            ({"unit": "usd"}, 400)):
        response = await client.put("/v2/usage/cap", json=bad_cap)
        assert response.status_code == status, bad_cap
        if status == 422:
            assert response.json()["error"]["code"] == "invalid_cap"
    cap = (await client.put("/v2/usage/cap", json={"amount": 30, "unit": "usd"})).json()
    assert cap["cap"] == {"amount": "30", "unit": "usd", "near_ratio": "0.8"} and cap["undo"]
    removed = (await client.put("/v2/usage/cap", json={"amount": None})).json()
    assert removed["cap"] == {"amount": None, "unit": None, "near_ratio": None}
    usage = (await client.get("/v2/usage")).json()
    assert usage["cap"] is None
    assert set(usage["by_purpose"]) == {"owner_task", "proactive", "verification", "artisan",
                                        "onboarding"}
    assert {"search", "by_day", "priced"} <= set(usage)
    assert "cost" not in (await client.get("/v2/usage", params={"month": "2026-01"})).json()["totals"]
    bad = await client.put("/v2/models/key", json={"provider": "openai", "api_key": "nope"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "key_invalid"
    missing = await client.put("/v2/models/key", json={"provider": "openai"})
    assert missing.json()["error"]["code"] == "key_required"
    secret = "sk-test-0123456789abcd"
    key = await client.put("/v2/models/key", json={"provider": "openai", "api_key": secret})
    assert key.status_code == 200 and secret not in key.text and key.json()["configured"]
    assert key.json()["undo"]["undo_id"]
    assert secret not in (await client.get("/v2/models/provider")).text
    assert (await client.get("/v2/me")).json()["model_configured"] is True
    artifact = (await client.get("/v2/artifacts/art-301")).json()
    first = await client.get(f"/v2/files/{artifact['file_id']}", params={"version": 1})
    assert first.status_code == 200 and "attachment" in first.headers["content-disposition"]
    assert first.headers["x-content-type-options"] == "nosniff"
    html = await client.get("/v2/files/file-302")
    assert html.status_code == 200 and "attachment" in html.headers["content-disposition"]
    assert html.headers["content-type"].startswith("text/plain"), "artisan HTML is never served as text/html"
    assert html.headers["x-content-type-options"] == "nosniff"


async def test_export_and_delete_account(client: httpx.AsyncClient) -> None:
    """导出：202 导出号，状态 JSON 走到 ready，``?download=1`` 是 zip 附件；注销要邮箱对上，202 ``erasing`` 并退出。"""
    await _login(client)
    export_id = (await client.post("/v2/me/export")).json()["export_id"]
    assert (await client.post("/v2/me/export")).json()["export_id"] == export_id
    early = await client.get(f"/v2/me/export/{export_id}", params={"download": 1})
    assert early.status_code == 404, "nothing to download before it is ready"
    statuses = [(await client.get(f"/v2/me/export/{export_id}")).json() for _ in range(2)]
    assert set(statuses[0]) == {"export_id", "status", "requested_at", "finished_at",
                                "failed_exportable"}
    assert [s["status"] for s in statuses] == ["running", "ready"]
    package = await client.get(f"/v2/me/export/{export_id}", params={"download": 1})
    assert package.headers["content-type"] == "application/zip"
    assert package.headers["content-disposition"].startswith("attachment")
    assert package.content.startswith(b"PK")
    assert (await client.get("/v2/me/export/exp-nope")).status_code == 404
    wrong = await client.post("/v2/me/delete", json={"email_confirmation": "x@example.com"})
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (400, "invalid_request")
    gone = await client.post("/v2/me/delete", json={"email_confirmation": EMAIL.upper()})
    assert (gone.status_code, gone.json()) == (202, {"status": "erasing"})
    assert (await client.get("/v2/me")).status_code == 401


async def test_connections_follow_the_real_shapes(client: httpx.AsyncClient) -> None:
    """连接：总览形状；Google 起步给 ``data.authorize_url``，回调 303 回 ``/more/connections``；
    搜索两家改搜索设置；定正本带撤回；断开回 ``{provider, revoked, notice?}``。"""
    await _login(client)
    overview = (await client.get("/v2/connections")).json()
    assert set(overview) == {"connections", "primary", "search"}
    assert set(overview["primary"]) == {"calendar", "todo", "contact"}
    start = await client.post("/v2/connections/google/start")
    url = start.json()["data"]["authorize_url"]
    assert start.json()["ok"] is True and "xp_conn_nonce" in start.cookies
    back = await client.get(url)
    assert back.status_code == 303
    landing = httpx.URL(back.headers["location"])
    assert landing.path == "/more/connections"
    assert landing.params["status"] == "connected" and landing.params["connection"]
    assert landing.params["ask_primary"] == "calendar,contact"
    assert (await client.get(url)).headers["location"].endswith("reason=expired")
    denied = await client.get("/v2/connections/feishu/callback",
                              params={"error": "access_denied", "state": "x"})
    assert httpx.URL(denied.headers["location"]).params["reason"] == "denied"
    key = (await client.post("/v2/connections/search-key/start", json={"api_key": "k-1"})).json()
    assert key["ok"] and key["data"]["provider"] == "search-key" and key["data"]["key_connection_id"]
    assert (await client.post("/v2/connections/search-key/start", json={})).status_code == 400
    model = (await client.post("/v2/connections/search-model/start")).json()
    assert set(model["data"]) == {"enabled", "provider", "key_connection_id"}
    primary = (await client.put("/v2/connections/primary",
                                json={"kind": "todo", "connection_id": "conn-f1"})).json()
    assert primary["data"] == {"kind": "todo", "connection_id": "conn-f1", "previous": None}
    assert primary["undo"]["undo_id"]
    assert (await client.put("/v2/connections/primary",
                             json={"kind": "todos", "connection_id": None})).status_code == 400
    assert (await client.put("/v2/connections/primary",
                             json={"kind": "todo"})).status_code == 400
    assert (await client.put("/v2/connections/primary",
                             json={"kind": "todo", "connection_id": "c-x"})).status_code == 404
    feishu = (await client.delete("/v2/connections/conn-f1")).json()
    assert feishu["data"]["provider"] == "feishu" and feishu["data"]["revoked"] is False
    assert feishu["data"]["notice"] and feishu["undo"] is None
    google = (await client.delete("/v2/connections/conn-g1")).json()
    assert google["data"] == {"provider": "google", "revoked": True}
    assert (await client.delete("/v2/connections/conn-g1")).status_code == 404


async def test_notifications_follow_the_real_shapes(client: httpx.AsyncClient) -> None:
    """通知：列表 ``items`` 加游标与设置；改设置回设置加 ``undo``；不合法 422。"""
    await _login(client)
    listing = (await client.get("/v2/notifications", params={"limit": 2})).json()
    assert set(listing) == {"items", "next_after", "settings", "remaining_today",
                            "email_available"}
    assert len(listing["items"]) == 2 and listing["next_after"] == "ntf-402"
    rest = (await client.get("/v2/notifications", params={"after": "ntf-402"})).json()
    assert [i["notification_id"] for i in rest["items"]] == ["ntf-398"]
    assert rest["next_after"] is None
    unread = (await client.get("/v2/notifications", params={"unread": "true"})).json()
    assert all(not item["read"] for item in unread["items"])
    changed = (await client.put("/v2/notifications/settings", json={"daily_limit": 12})).json()
    assert changed["daily_limit"] == 12 and changed["undo"]["undo_id"]
    assert set(changed) - {"undo"} == set((await client.get(
        "/v2/notifications/settings")).json())
    for body, code in (({"daily_limit": 21}, "invalid_settings"),
                       ({"brief_time": "8am"}, "invalid_settings"),
                       ({"brief_local_time": "08:00"}, "invalid_settings"),
                       ({}, "nothing_to_change")):
        response = await client.put("/v2/notifications/settings", json=body)
        assert (response.status_code, response.json()["error"]["code"]) == (422, code), body
    feishu = await client.put("/v2/notifications/settings", json={"self_message_enabled": True})
    assert (feishu.status_code, feishu.json()["error"]["code"]) == (409, "self_message_unavailable")


async def test_memory_follows_the_real_shapes(client: httpx.AsyncClient) -> None:
    """记忆：断言字段同 ``assertion_json``；PATCH 体 ``{value}`` 与 ``{state}`` 只给一个，否则 400；撤回后默认查不到。"""
    await _login(client)
    found = (await client.get("/v2/memory", params={"q": "高铁"})).json()["assertions"]
    assert len(found) == 1 and {"predicate_text", "label", "revision_id"} <= set(found[0])
    target = found[0]["id"]
    for body in ({}, {"value": "a", "state": "verified"}, {"state": "active"}, {"value": 3},
                 {"value": "a", "x": 1}):
        assert (await client.patch(f"/v2/memory/{target}", json=body)).status_code == 400, body
    corrected = (await client.patch(f"/v2/memory/{target}", json={"value": "坐高铁选过道"})).json()
    assert corrected["ok"] and corrected["undo"] and corrected["data"]["value"] == "坐高铁选过道"
    assert corrected["data"]["revision_id"] != found[0]["revision_id"]
    long = (await client.patch(f"/v2/memory/{target}", json={"value": "x" * 2001})).json()
    assert long["ok"] is False and long["reason"]
    retracted = (await client.patch(f"/v2/memory/{target}", json={"state": "retracted"})).json()
    assert retracted["data"]["state"] == "retracted"
    assert (await client.get("/v2/memory", params={"q": "高铁"})).json()["assertions"] == []
    inactive = await client.get("/v2/memory", params={"q": "高铁", "include_inactive": "true"})
    assert len(inactive.json()["assertions"]) == 1
    assert (await client.get("/v2/memory", params={"q": " "})).status_code == 400
    forgot = (await client.delete(f"/v2/memory/{target}")).json()
    assert forgot["ok"] and forgot["undo"] is None
    assert (await client.delete(f"/v2/memory/{target}")).status_code == 404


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
    for path in ("/", "/login", "/signup", "/setup", "/verify-email", "/reset-password",
                 "/more/todos", "/me/usage"):
        response = await client.get(path)
        assert response.status_code == 200, path
        assert response.text == SHELL_HTML
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["content-security-policy"] == "frame-ancestors 'none'"
    asset = await client.get("/assets/v1/probe.js")
    assert asset.status_code == 200 and asset.text == "// probe\n"
    outside = await client.get("/assets/%2e%2e/secret.txt")  # 越出静态目录读上一层
    assert outside.status_code == 404
