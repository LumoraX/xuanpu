"""假服务：注册、登录（邮箱、Google、飞书）、找回口令，以及「我」、偏好、导出与注销。

形状照真服务 ``server/api/v2/owner.py``（文档 ``docs/architecture/http-api.md`` 的「第一版 /v2：主人与账号」）：

- 请求体拒收多余字段（400）；邮箱或口令不合格、链接令牌无效一律 400 ``invalid_request``；口令至少 10 位；
- 邮件里的链接是 ``{站点}/verify-email#token=…``、``/reset-password#token=…``，开通与邀请是
  ``/setup#token=…``、``/signup#token=…``；令牌只在片段里，从不进查询串。假服务不真发信，「发出」的
  邮件记在 ``state.outbox``（``GET /__mock/outbox`` 可取），预置的开通、邀请令牌见 ``SETUP_TOKEN``、``INVITE_TOKEN``；
- 为了验收方便，不带令牌的注册当场就建好账号（能直接登录），同时「发出」验证信；
- 第三方登录：``POST …/start`` 回 ``{location}``（指向假服务自己的 callback），``GET …/start`` 直接 302；
  两者都写 ``xp_oauth``（值是 state），callback 核对 state 与 cookie，成功登录并 302 到 ``return_to``。
"""

from __future__ import annotations

import copy
import io
import json
import zipfile
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tests.web.v1._mock_state import SESSION_COOKIE, Account, MockError, json_object, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

    from tests.web.v1._mock_state import MockState

OAUTH_PROVIDERS = frozenset({"google", "feishu"})
"""能用来登录的第三方。"""

OAUTH_COOKIE = "xp_oauth"
"""第三方登录尝试的 cookie（值是 ``state``）。"""

MIN_PASSWORD = 10
"""口令至少几位（同真服务 ``MIN_PASSWORD_LENGTH``）。"""

LINK_INVALID = "link is invalid or expired"


def _with_session(response: Response, token: str) -> Response:
    """给响应设上会话 cookie。"""
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", path="/")
    return response


def _clear(response: Response, name: str) -> Response:
    """清一个 cookie。"""
    response.delete_cookie(name, path="/", httponly=True, samesite="lax")
    return response


def safe_return_to(raw: str | None) -> str:
    """只收站内路径：单个 ``/`` 开头、第二个字符不是 ``/`` 或 ``\\``、没有控制字符与反斜杠，否则 ``/``。"""
    if raw is None or not raw.startswith("/") or raw[1:2] in ("/", "\\"):
        return "/"
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw) or "\\" in raw:
        return "/"
    return raw


async def _body(request: Request, allowed: set[str]) -> dict[str, Any]:
    """读 JSON 对象请求体；多余字段 400。"""
    body = await json_object(request)
    extra = set(body) - allowed
    if extra:
        raise MockError(400, "invalid_request", f"unknown fields {sorted(extra)}")
    return body


def _text(body: dict[str, Any], key: str) -> str:
    """取一个必填的非空字符串字段；缺了 400。"""
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MockError(400, "invalid_request", f"{key} is required")
    return value.strip()


def _email(body: dict[str, Any], key: str = "email") -> str:
    """取邮箱并规整成小写；不像邮箱 400。"""
    email = _text(body, key).lower()
    local, _, domain = email.partition("@")
    if not local or "." not in domain:
        raise MockError(400, "invalid_request", "email is not valid")
    return email


def _password(body: dict[str, Any]) -> str:
    """取新口令；短于 ``MIN_PASSWORD`` 400。"""
    password = _text(body, "password")
    if len(password) < MIN_PASSWORD:
        raise MockError(400, "invalid_request", f"password needs at least {MIN_PASSWORD} characters")
    return password


def _send(state: MockState, request: Request, to: str, purpose: str, page: str) -> None:
    """「发」一封带一次性链接的信：令牌记进 ``links``，链接 ``{站点}/{page}#token=…`` 记进 ``outbox``。"""
    token = state.next_id(f"tok-{purpose}")
    state.links[token] = (purpose, to)
    base = str(request.base_url).rstrip("/")
    state.outbox.append({"to": to, "purpose": purpose, "link": f"{base}/{page}#token={token}"})


def _new_account(state: MockState, email: str, password: str, body: dict[str, Any]) -> Account:
    """建一个账号（口令登录方式已验证）。"""
    me = copy.deepcopy(state.data["me"])
    me.update(owner_id=state.next_id("own"), email=email, model_configured=False,
              display_name=body.get("display_name") or email.split("@", 1)[0],
              locale=body.get("locale") or me["locale"],
              timezone=body.get("timezone") or me["timezone"],
              login_methods=[{"kind": "password", "email": email, "verified": True}])
    account = Account(password, me)
    state.accounts[email] = account
    return account


def _redeem(state: MockState, token: str, email: str | None) -> tuple[str, str | None]:
    """兑现开通或邀请令牌；无效、或带邮箱的邀请与 ``email`` 不符 400（后者把令牌放回去）。"""
    link = state.links.pop(token, None)
    if link is None or link[0] not in ("setup", "invite"):
        if link is not None:
            state.links[token] = link
        raise MockError(400, "invalid_request", LINK_INVALID)
    if link[1] is not None and link[1] != email:
        state.links[token] = link
        raise MockError(400, "invalid_request", "this invitation is for another email")
    return link


async def signup(request: Request) -> Response:
    """注册：带有效令牌 201 并登录；否则 202（邮箱已被占用也 202，不透露）。"""
    state = mock_of(request)
    body = await _body(request, {"email", "password", "display_name", "locale", "timezone",
                                 "setup_token"})
    email, password = _email(body), _password(body)
    token = body.get("setup_token")
    if token is not None:
        link = _redeem(state, str(token), email)
        if email in state.accounts:
            state.links[str(token)] = link  # 没用上，放回去
            raise MockError(409, "login_taken", "this email is already registered")
        account = _new_account(state, email, password, body)
        response = JSONResponse({"owner_id": account.me["owner_id"]}, status_code=201)
        return _with_session(response, state.open_session(email))
    if email in state.accounts:
        _send(state, request, email, "reset", "reset-password")  # 真服务给已注册的邮箱发找回信
    else:
        _new_account(state, email, password, body)
        _send(state, request, email, "verify_email", "verify-email")
    return JSONResponse({"status": "verification_sent"}, status_code=202)


async def verify_email(request: Request) -> Response:
    """兑现验证链接：登录并回 ``{owner_id}``；令牌无效 400。"""
    state = mock_of(request)
    token = _text(await _body(request, {"token"}), "token")
    link = state.links.pop(token, None)
    if link is None or link[0] != "verify_email" or link[1] not in state.accounts:
        raise MockError(400, "invalid_request", LINK_INVALID)
    email = str(link[1])
    response = JSONResponse({"owner_id": state.accounts[email].me["owner_id"]})
    return _with_session(response, state.open_session(email))


async def login(request: Request) -> Response:
    """邮箱口令登录：对了回 ``{owner_id}`` 并设会话 cookie，不对一律 401。"""
    state = mock_of(request)
    body = await _body(request, {"email", "password"})
    email, password = _text(body, "email").lower(), _text(body, "password")
    account = state.accounts.get(email)
    if account is None or account.password != password:
        raise MockError(401, "unauthenticated", "email or password is wrong")
    response = JSONResponse({"owner_id": account.me["owner_id"]})
    return _with_session(response, state.open_session(email))


async def logout(request: Request) -> Response:
    """退出：删会话，204（没会话也 204）。"""
    mock_of(request).sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
    return _clear(Response(status_code=204), SESSION_COOKIE)


async def password_forgot(request: Request) -> Response:
    """找回口令：注册过就「发」重设信；不论如何都 202。"""
    state = mock_of(request)
    email = _text(await _body(request, {"email"}), "email").lower()
    if email in state.accounts:
        _send(state, request, email, "reset", "reset-password")
    return JSONResponse({"status": "sent_if_registered"}, status_code=202)


async def password_reset(request: Request) -> Response:
    """兑现重设链接：设新口令、该账号全部会话失效；令牌无效或口令不合格 400。"""
    state = mock_of(request)
    body = await _body(request, {"token", "password"})
    token, password = _text(body, "token"), _password(body)
    link = state.links.pop(token, None)
    if link is None or link[0] != "reset" or link[1] not in state.accounts:
        raise MockError(400, "invalid_request", LINK_INVALID)
    email = str(link[1])
    state.accounts[email].password = password
    for session in [k for k, v in state.sessions.items() if v == email]:
        del state.sessions[session]
    return JSONResponse({"ok": True})


def _oauth_begin(request: Request, intent: Any, return_to: Any, setup_token: Any) -> str:
    """登记一次第三方登录尝试，交回 state；提供方不认识 404，``intent=link`` 没登录 401。"""
    state = mock_of(request)
    provider = request.path_params["provider"]
    if provider not in OAUTH_PROVIDERS:
        raise MockError(404, "not_found", f"unknown provider {provider}")
    if intent not in ("login", "link"):
        raise MockError(400, "invalid_request", "intent must be login or link")
    if intent == "link":
        state.me(request)
    if return_to is not None and not isinstance(return_to, str):
        raise MockError(400, "invalid_request", "return_to must be a string")
    attempt = state.next_id("st")
    state.oauth[attempt] = {"provider": provider, "intent": intent,
                            "return_to": safe_return_to(return_to), "setup_token": setup_token}
    return attempt


def _callback_url(provider: str, attempt: str) -> str:
    """假服务自己的回调地址（真服务是提供方的授权页）。"""
    return f"/v2/auth/oauth/{provider}/callback?" + urlencode({"state": attempt, "code": "mock"})


async def oauth_start(request: Request) -> Response:
    """GET 发起：302 到回调并写 ``xp_oauth``；不收 ``setup_token``。"""
    query = request.query_params
    attempt = _oauth_begin(request, query.get("intent", "login"), query.get("return_to"), None)
    response = RedirectResponse(_callback_url(request.path_params["provider"], attempt),
                                status_code=302)
    response.set_cookie(OAUTH_COOKIE, attempt, httponly=True, samesite="lax", path="/")
    return response


async def oauth_start_post(request: Request) -> Response:
    """POST 发起（网页按钮走这条）：200 ``{location}`` 并写 ``xp_oauth``；可带 ``setup_token``。"""
    body = await _body(request, {"intent", "return_to", "setup_token"})
    attempt = _oauth_begin(request, body.get("intent", "login"), body.get("return_to"),
                           body.get("setup_token"))
    response = JSONResponse({"location": _callback_url(request.path_params["provider"], attempt)})
    response.set_cookie(OAUTH_COOKIE, attempt, httponly=True, samesite="lax", path="/")
    return response


async def oauth_callback(request: Request) -> Response:
    """回调：state 要与 ``xp_oauth`` 一致；登录（带令牌的建新账号）并 302 到 ``return_to``；不论成败清 cookie。"""
    state = mock_of(request)
    if request.path_params["provider"] not in OAUTH_PROVIDERS:
        raise MockError(404, "not_found", "unknown provider")
    given = request.query_params.get("state")
    attempt = state.oauth.pop(given, None) if given and given == request.cookies.get(
        OAUTH_COOKIE) else None
    if attempt is None:
        return _clear(JSONResponse({"error": {"code": "unauthenticated",
                                              "message": "sign-in attempt is not valid"}},
                                   status_code=401), OAUTH_COOKIE)
    response = RedirectResponse(attempt["return_to"], status_code=302)
    if attempt["intent"] == "login":
        email = state.data["me"]["email"]
        if attempt["setup_token"] is not None:
            email = f"{attempt['provider']}.{state.next_id('new')}@example.com"
            _redeem(state, str(attempt["setup_token"]), email)
            _new_account(state, email, state.next_id("pw-unused"), {})
        _with_session(response, state.open_session(email))
    return _clear(response, OAUTH_COOKIE)


async def get_me(request: Request) -> Response:
    """当前主人。"""
    return JSONResponse(mock_of(request).me(request))


async def put_preferences(request: Request) -> Response:
    """改画法与天眼开关；多余字段或类型不对 400。"""
    me = mock_of(request).me(request)
    body = await _body(request, {"skin", "tianyan"})
    if "skin" in body and not isinstance(body["skin"], str):
        raise MockError(400, "invalid_request", "skin must be a string")
    if "tianyan" in body and not isinstance(body["tianyan"], bool):
        raise MockError(400, "invalid_request", "tianyan must be a boolean")
    me["preferences"].update(body)
    return JSONResponse({"preferences": me["preferences"]})


EXPORT_KEYS = ("export_id", "status", "requested_at", "finished_at", "failed_exportable")


async def start_export(request: Request) -> Response:
    """开始导出：202 交回导出号；已有进行中的交回那一个。"""
    state = mock_of(request)
    owner = state.me(request)["owner_id"]
    for export in state.exports.values():
        if export["owner_id"] == owner and export["status"] in ("queued", "running"):
            return JSONResponse({"export_id": export["export_id"]}, status_code=202)
    export_id = state.next_id("exp")
    state.exports[export_id] = {"export_id": export_id, "owner_id": owner, "status": "queued",
                                "requested_at": state.clock.stamp(), "finished_at": None,
                                "failed_exportable": None}
    return JSONResponse({"export_id": export_id}, status_code=202)


def _export_zip(me: dict[str, Any]) -> bytes:
    """导出包：一个 zip，里面是主人资料（内存里造，很小）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("me.json", json.dumps(me, ensure_ascii=False, indent=2))
    return buffer.getvalue()


async def get_export(request: Request) -> Response:
    """导出状态：每问一次往前走一步（queued → running → ready）；``?download=1`` 取 zip。"""
    state = mock_of(request)
    me = state.me(request)
    export = state.exports.get(request.path_params["export_id"])
    if export is None or export["owner_id"] != me["owner_id"]:
        raise MockError(404, "not_found", "export not found")
    if request.query_params.get("download") == "1":
        if export["status"] != "ready":
            raise MockError(404, "not_found", "export package not found")
        name = f"xuanpu-export-{export['export_id']}.zip"
        return Response(_export_zip(me), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})
    step = {"queued": "running", "running": "ready"}
    if export["status"] in step:
        export["status"] = step[export["status"]]
        if export["status"] == "ready":
            export["finished_at"] = state.clock.stamp()
    return JSONResponse({key: export[key] for key in EXPORT_KEYS})


async def delete_account(request: Request) -> Response:
    """注销：要重输一遍邮箱，对不上 400；对上了 202 ``erasing``，账号与全部会话作废并清 cookie。"""
    state = mock_of(request)
    me = state.me(request)
    confirmation = _text(await _body(request, {"email_confirmation"}), "email_confirmation")
    if confirmation.lower() != me["email"]:
        raise MockError(400, "invalid_request", "email does not match this account")
    for session in [k for k, v in state.sessions.items() if v == me["email"]]:
        del state.sessions[session]
    state.accounts.pop(me["email"], None)
    return _clear(JSONResponse({"status": "erasing"}, status_code=202), SESSION_COOKIE)


def routes() -> list[Route]:
    """这一组的路由。"""
    return [
        Route("/v2/auth/signup", signup, methods=["POST"]),
        Route("/v2/auth/login", login, methods=["POST"]),
        Route("/v2/auth/oauth/{provider}/start", oauth_start, methods=["GET"]),
        Route("/v2/auth/oauth/{provider}/start", oauth_start_post, methods=["POST"]),
        Route("/v2/auth/oauth/{provider}/callback", oauth_callback, methods=["GET"]),
        Route("/v2/auth/logout", logout, methods=["POST"]),
        Route("/v2/auth/verify-email", verify_email, methods=["POST"]),
        Route("/v2/auth/password/forgot", password_forgot, methods=["POST"]),
        Route("/v2/auth/password/reset", password_reset, methods=["POST"]),
        Route("/v2/me", get_me, methods=["GET"]),
        Route("/v2/me/preferences", put_preferences, methods=["PUT"]),
        Route("/v2/me/export", start_export, methods=["POST"]),
        Route("/v2/me/export/{export_id}", get_export, methods=["GET"]),
        Route("/v2/me/delete", delete_account, methods=["POST"]),
    ]
