"""假服务：注册、登录（邮箱、Google、飞书）、找回口令，以及「我」、偏好、导出与注销。"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tests.web.v1._mock_state import SESSION_COOKIE, Account, MockError, json_object, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

OAUTH_PROVIDERS = frozenset({"google", "feishu"})
"""能用来登录的第三方。"""

MIN_PASSWORD = 8
"""口令至少几位。"""


def _with_session(response: Response, token: str) -> Response:
    """给响应设上会话 cookie。"""
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", path="/")
    return response


def safe_return_to(raw: str | None) -> str:
    """只认站内路径（以 ``/`` 开头、不是 ``//``）；其余回首页。"""
    if raw and raw.startswith("/") and not raw.startswith("//"):
        return raw
    return "/"


def _text(body: dict[str, Any], key: str) -> str:
    """取一个必填的非空字符串字段；缺了 400。"""
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MockError(400, "invalid_request", f"{key} is required")
    return value.strip()


async def signup(request: Request) -> Response:
    """注册：记下账号，回 202 让主人去邮箱验证；邮箱已注册 409，口令太短 422。"""
    state = mock_of(request)
    body = await json_object(request)
    email, password = _text(body, "email").lower(), _text(body, "password")
    if email in state.accounts:
        raise MockError(409, "email_taken", "email already registered")
    if len(password) < MIN_PASSWORD:
        raise MockError(422, "weak_password", "password too short")
    base = copy.deepcopy(state.data["me"])
    base.update(owner_id=state.next_id("own"), email=email, model_configured=False,
                display_name=body.get("display_name") or email.split("@", 1)[0],
                locale=body.get("locale") or base["locale"],
                timezone=body.get("timezone") or base["timezone"], login_methods=["email"])
    state.accounts[email] = Account(password, base)
    return JSONResponse({"status": "verification_sent"}, status_code=202)


async def login(request: Request) -> Response:
    """邮箱口令登录：对了回 ``{owner_id}`` 并设会话 cookie，不对 401。"""
    state = mock_of(request)
    body = await json_object(request)
    email, password = _text(body, "email").lower(), _text(body, "password")
    account = state.accounts.get(email)
    if account is None or account.password != password:
        raise MockError(401, "invalid_credentials", "email or password is wrong")
    response = JSONResponse({"owner_id": account.me["owner_id"]})
    return _with_session(response, state.open_session(email))


async def oauth_start(request: Request) -> Response:
    """第三方登录起点：假服务直接 302 到自己的 callback。"""
    provider = request.path_params["provider"]
    if provider not in OAUTH_PROVIDERS:
        raise MockError(404, "not_found", f"unknown provider {provider}")
    query = urlencode({"state": mock_of(request).next_id("st"),
                       "return_to": safe_return_to(request.query_params.get("return_to"))})
    return RedirectResponse(f"/v2/auth/oauth/{provider}/callback?{query}", status_code=302)


async def oauth_callback(request: Request) -> Response:
    """第三方登录回调：以演示账号登录，302 到 ``return_to``。"""
    state = mock_of(request)
    provider = request.path_params["provider"]
    if provider not in OAUTH_PROVIDERS:
        raise MockError(404, "not_found", f"unknown provider {provider}")
    target = safe_return_to(request.query_params.get("return_to"))
    response = RedirectResponse(target, status_code=302)
    return _with_session(response, state.open_session(state.data["me"]["email"]))


async def logout(request: Request) -> Response:
    """退出：删会话，204。"""
    mock_of(request).sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


async def verify_email(request: Request) -> Response:
    """验证邮箱：令牌 ``expired`` 回 410，其余 200。"""
    token = _text(await json_object(request), "token")
    if token == "expired":
        raise MockError(410, "token_expired", "verification link expired")
    return JSONResponse({"status": "verified"})


async def password_forgot(request: Request) -> Response:
    """找回口令：不论邮箱是否注册过都回 202（不泄露账号是否存在）。"""
    _text(await json_object(request), "email")
    return JSONResponse({"status": "email_sent_if_registered"}, status_code=202)


async def password_reset(request: Request) -> Response:
    """重置口令：令牌 ``expired`` 回 410，口令太短 422，其余 200。"""
    body = await json_object(request)
    token, password = _text(body, "token"), _text(body, "password")
    if token == "expired":
        raise MockError(410, "token_expired", "reset link expired")
    if len(password) < MIN_PASSWORD:
        raise MockError(422, "weak_password", "password too short")
    return JSONResponse({"status": "password_reset"})


async def get_me(request: Request) -> Response:
    """当前主人。"""
    return JSONResponse(mock_of(request).me(request))


async def put_preferences(request: Request) -> Response:
    """改画法与天眼开关；类型不对 422。"""
    me = mock_of(request).me(request)
    body = await json_object(request)
    if "skin" in body and not isinstance(body["skin"], str):
        raise MockError(422, "invalid_preferences", "skin must be a string")
    if "tianyan" in body and not isinstance(body["tianyan"], bool):
        raise MockError(422, "invalid_preferences", "tianyan must be a boolean")
    extra = set(body) - {"skin", "tianyan"}
    if extra:
        raise MockError(422, "invalid_preferences", f"unknown fields {sorted(extra)}")
    me["preferences"].update(body)
    return JSONResponse({"preferences": me["preferences"]})


async def start_export(request: Request) -> Response:
    """开始导出：202 交回导出号。"""
    state = mock_of(request)
    state.me(request)
    export_id = state.next_id("exp")
    state.exports[export_id] = 0
    return JSONResponse({"export_id": export_id}, status_code=202)


async def get_export(request: Request) -> Response:
    """导出进度：第一次问是 ``pending``，之后 ``ready`` 并给下载地址。"""
    state = mock_of(request)
    me = state.me(request)
    export_id = request.path_params["export_id"]
    if export_id not in state.exports:
        raise MockError(404, "not_found", f"export {export_id} not found")
    state.exports[export_id] += 1
    if state.exports[export_id] == 1:
        return JSONResponse({"export_id": export_id, "state": "pending"})
    file_id = f"file-{export_id}"
    state.files[file_id] = {"name": f"{export_id}.json", "content_type": "application/json",
                            "versions": {"1": json.dumps(me, ensure_ascii=False).encode()}}
    return JSONResponse({"export_id": export_id, "state": "ready",
                         "download_url": f"/v2/files/{file_id}"})


async def delete_account(request: Request) -> Response:
    """注销：要重输一遍邮箱，对不上 422；对上了 202 并退出。"""
    state = mock_of(request)
    me = state.me(request)
    if _text(await json_object(request), "email").lower() != me["email"]:
        raise MockError(422, "email_mismatch", "email does not match this account")
    state.sessions.pop(request.cookies.get(SESSION_COOKIE, ""), None)
    return JSONResponse({"status": "deletion_scheduled"}, status_code=202)


def routes() -> list[Route]:
    """这一组的路由。"""
    return [
        Route("/v2/auth/signup", signup, methods=["POST"]),
        Route("/v2/auth/login", login, methods=["POST"]),
        Route("/v2/auth/oauth/{provider}/start", oauth_start, methods=["GET"]),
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
