"""``/v2`` 的主人接口（主人线 L1）：注册登录、第三方登录、我、偏好、导出、注销。

这里只做 HTTP 翻译：解请求体、调 ``server/kernel/owner/`` 里的服务（账号、OAuth、导出）或命令总线、
写 cookie；业务规则都在那边。端口在请求时才取（``composer.port``），所以没接主人线的假组合里
本模块照样能挂上。会话 cookie 一律经 ``deps.set_session_cookie`` 写（桌面接力也复用它）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, SecretStr

from server.api.v2.deps import SESSION_COOKIE, OwnerScope, require_scope, set_session_cookie
from server.kernel.commands import CommandBus
from server.kernel.errors import (
    InvalidRequestError,
    NotFoundError,
    PlatformError,
    RuntimeUnavailableError,
)
from server.kernel.export_runner import ExportRunner
from server.kernel.models.ports import ModelGateway
from server.kernel.owner.accounts import OwnerAccounts
from server.kernel.owner.identity.cookies import check_cookie_request, cookie_values
from server.kernel.owner.oauth import OwnerOAuth
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import OrgAdminVerifier, OwnerId

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.owner.accounts import SignedIn
    from server.kernel.scope import Scope

__all__ = ["OAUTH_COOKIE", "router"]

_log = logging.getLogger(__name__)

OAUTH_COOKIE = "xp_oauth"
"""第三方登录尝试的 cookie（值是 ``state``，防登录伪造）。"""
Provider = Literal["google", "feishu"]


class _Body(BaseModel):
    """请求体的共同设置：不收多余字段。"""

    model_config = ConfigDict(extra="forbid")


class SignupBody(_Body):
    """注册。"""

    email: str
    password: SecretStr
    display_name: str | None = None
    locale: str | None = None
    timezone: str | None = None
    setup_token: str | None = None


class TokenBody(_Body):
    """验证邮箱。"""

    token: str


class LoginBody(_Body):
    """登录。"""

    email: str
    password: SecretStr


class ForgotBody(_Body):
    """忘记口令。"""

    email: str


class ResetBody(_Body):
    """重置口令。"""

    token: str
    password: SecretStr


class PreferencesBody(_Body):
    """改偏好。"""

    skin: str | None = None
    tianyan: bool | None = None
    skin_prefs: dict[str, Any] | None = None


class OAuthStartBody(_Body):
    """第三方登录发起（POST 变体）：``setup_token`` 只能走这里，不进网址。"""

    intent: Literal["login", "link"] = "login"
    return_to: str | None = None
    setup_token: str | None = None


class DeleteBody(_Body):
    """注销：再输入一遍邮箱。"""

    email_confirmation: str


def _secure(composer: Composer) -> bool:
    """``public_url`` 是 https 才给 cookie 加 Secure；没配 ``public_url`` 抛 503（不发 cookie）。"""
    url = composer.server.public_url
    if url is None:
        raise RuntimeUnavailableError("没有配置 public_url，不能登录")
    return url.startswith("https://")


def _clear_cookie(response: Response, name: str, secure: bool) -> None:
    """清一个 cookie（属性要与写入时一致）。"""
    response.delete_cookie(name, path="/", secure=secure, httponly=True, samesite="lax")


def _signed(signed_in: SignedIn, secure: bool, status: int = 200) -> JSONResponse:
    """登录成功的响应：写 cookie，体里只有主人号。"""
    response = JSONResponse({"owner_id": signed_in.owner_id}, status_code=status,
                            headers={"Cache-Control": "no-store"})
    set_session_cookie(response, signed_in, secure=secure)
    return response


def _client_ip(request: Request) -> str:
    """限速用的客户端地址。"""
    return request.client.host if request.client else "unknown"


def _only(request: Request, name: str) -> str | None:
    """请求里某个 cookie 恰好一个才认，否则按没带。"""
    values = cookie_values(request.headers.getlist("cookie"), name=name)
    return values[0] if len(values) == 1 else None


def _auth_routes(api: APIRouter, composer: Composer) -> None:
    """注册、验证、登录、登出、找回与重置。"""

    def accounts() -> OwnerAccounts:
        """账号服务。"""
        return cast("OwnerAccounts", composer.port(OwnerAccounts))

    @api.post("/auth/signup")
    async def signup(body: SignupBody, request: Request) -> JSONResponse:
        """有令牌直接建主人并登录（201）；否则发验证信（202）。"""
        secure = _secure(composer)
        signed = await accounts().signup(
            email=body.email, password=body.password.get_secret_value(),
            display_name=body.display_name, locale=body.locale, timezone=body.timezone,
            setup_token=body.setup_token, client_ip=_client_ip(request))
        if signed is None:
            return JSONResponse({"status": "verification_sent"}, status_code=202)
        return _signed(signed, secure, 201)

    @api.post("/auth/verify-email")
    async def verify_email(body: TokenBody) -> JSONResponse:
        """兑现验证链接：建主人并登录。"""
        secure = _secure(composer)
        return _signed(await accounts().verify_email(body.token), secure)

    @api.post("/auth/login")
    async def login(body: LoginBody) -> JSONResponse:
        """邮箱口令登录；失败统一 401。"""
        secure = _secure(composer)
        return _signed(await accounts().login(body.email, body.password.get_secret_value()),
                       secure)

    @api.post("/auth/logout")
    async def logout(request: Request) -> Response:
        """删本会话并清 cookie；没会话也 204。"""
        token = _only(request, SESSION_COOKIE)
        secure = _secure(composer)
        if token is not None:
            check_cookie_request(request.method, request.headers,
                                 public_origin=cast("str", composer.server.public_url))
            await accounts().logout(token)
        response = Response(status_code=204)
        _clear_cookie(response, SESSION_COOKIE, secure)
        return response

    @api.post("/auth/password/forgot", status_code=202)
    async def forgot(body: ForgotBody, request: Request) -> dict[str, str]:
        """发找回信；不透露邮箱在不在、也不透露有没有被限速，总是 202。"""
        await accounts().forgot_password(body.email, client_ip=_client_ip(request))
        return {"status": "sent_if_registered"}

    @api.post("/auth/password/reset")
    async def reset(body: ResetBody) -> dict[str, bool]:
        """兑现重置链接，设新口令。"""
        await accounts().reset_password(body.token, body.password.get_secret_value())
        return {"ok": True}


def _oauth_routes(api: APIRouter, composer: Composer) -> None:
    """Google 与飞书登录的发起与回调。"""

    def oauth() -> OwnerOAuth:
        """第三方登录流程。"""
        return cast("OwnerOAuth", composer.port(OwnerOAuth))

    async def begin(provider: Provider, request: Request, intent: Literal["login", "link"],
                    return_to: str | None, setup_token: str | None) -> tuple[str, str, int]:
        """发起一次登录或挂上，回（授权页地址，state，cookie 秒数）；``intent=link`` 要先登录。"""
        _secure(composer)
        owner = (await require_scope(request)).owner_id if intent == "link" else None
        began = await oauth().start(provider, intent=intent, return_to=return_to,
                                    link_owner_id=owner, setup_token=setup_token)
        return began.location, began.state, began.max_age

    def write_state(response: Response, state: str, max_age: int) -> None:
        """写 ``xp_oauth`` cookie（值是 state，防登录伪造）。"""
        response.set_cookie(OAUTH_COOKIE, state, max_age=max_age, path="/",
                            secure=_secure(composer), httponly=True, samesite="lax")

    @api.get("/auth/oauth/{provider}/start")
    async def start(provider: Provider, request: Request,
                    intent: Annotated[Literal["login", "link"], Query()] = "login",
                    return_to: Annotated[str | None, Query()] = None) -> Response:
        """302 到授权页并写 ``xp_oauth``；``intent=link`` 要先登录。不收 ``setup_token``（它不进网址）。"""
        location, state, max_age = await begin(provider, request, intent, return_to, None)
        response = RedirectResponse(location, status_code=302,
                                    headers={"Cache-Control": "no-store"})
        write_state(response, state, max_age)
        return response

    @api.post("/auth/oauth/{provider}/start")
    async def start_post(provider: Provider, body: OAuthStartBody, request: Request) -> Response:
        """同 GET，但参数在请求体里（可带 ``setup_token``）：200 ``{"location": 授权页}`` 并写 ``xp_oauth``。

        带着登录 cookie 的写请求照常过防跨站检查（``intent=link`` 还会经 ``require_scope`` 再核一次）。
        """
        _secure(composer)  # 没配 public_url 先 503，下面才有来源可核
        if cookie_values(request.headers.getlist("cookie"), name=SESSION_COOKIE):
            check_cookie_request(request.method, request.headers,
                                 public_origin=cast("str", composer.server.public_url))
        location, state, max_age = await begin(provider, request, body.intent, body.return_to,
                                               body.setup_token)
        response = JSONResponse({"location": location}, headers={"Cache-Control": "no-store"})
        write_state(response, state, max_age)
        return response

    @api.get("/auth/oauth/{provider}/callback")
    async def callback(provider: Provider, request: Request, state: str | None = None,
                       code: str | None = None) -> Response:
        """成功 302 到 ``return_to``（登录时写会话）；任何结果都清 ``xp_oauth``；出错回标准错误信封。"""
        # 没配 public_url 时不能登录（503），但也要把可能残留的 xp_oauth 清掉
        secure = (composer.server.public_url or "").startswith("https://")
        try:
            _secure(composer)
            done = await oauth().callback(provider, state=state,
                                          cookie_state=_only(request, OAUTH_COOKIE), code=code)
        except PlatformError as e:
            if e.status >= 500:
                _log.error("OAuth 回调失败：%s（%s）", e.message, e.code)
            response: Response = JSONResponse(
                {"error": {"code": e.code, "message": e.message}}, status_code=e.status)
        except Exception:
            # 未预料的异常：细节只进日志，与全局处理一样回 500，但也要清 xp_oauth
            _log.exception("OAuth 回调出现未处理的异常")
            response = JSONResponse(
                {"error": {"code": "internal_error", "message": "服务内部错误"}}, status_code=500)
        else:
            response = RedirectResponse(done.return_to, status_code=302,
                                        headers={"Cache-Control": "no-store"})
            if done.signed_in is not None:
                set_session_cookie(response, done.signed_in, secure=secure)
        _clear_cookie(response, OAUTH_COOKIE, secure)
        return response


async def _me(composer: Composer, scope: Scope) -> dict[str, Any]:
    """``GET /v2/me`` 的内容：资料、偏好、登录方式、模型有没有配；第三版开着时加组织与管理员字段。"""
    bus = cast("CommandBus", composer.port(CommandBus))
    profile = await bus.query(scope, "owner.profile", {})
    methods = await bus.query(scope, "owner.login_methods", {})
    provider = await cast("ModelGateway", composer.port(ModelGateway)).provider(scope)
    prefs: dict[str, Any] = {"skin": profile["skin"], "tianyan": profile["tianyan"]}
    if profile.get("skin_prefs"):
        prefs["skin_prefs"] = dict(profile["skin_prefs"])
    body: dict[str, Any] = {
        "owner_id": scope.owner_id, "email": profile["email"],
        "display_name": profile["display_name"], "locale": profile["locale"],
        "timezone": profile["timezone"], "model_configured": provider.configured,
        "login_methods": [{"kind": m["kind"], "email": m["email"], "verified": m["verified"]}
                          for m in methods],
        "preferences": prefs,
    }
    if composer.v3_active():
        owner_profile = await cast("OwnerProfiles", composer.port(OwnerProfiles)).profile(scope)
        actor_owner_id = scope.actor.id
        verifier = cast("OrgAdminVerifier | None", composer.ports().get(OrgAdminVerifier))
        managed = [] if verifier is None else [
            {"org_owner_id": str(item.org_owner_id), "display_name": item.display_name,
             "binding_id": item.binding_id}
            for item in await verifier.list_managed(OwnerId(actor_owner_id))
        ]
        body |= {
            "kind": owner_profile.kind,
            "actor_owner_id": actor_owner_id,
            "managed_organizations": managed,
        }
    return body


def _me_routes(api: APIRouter, composer: Composer) -> None:
    """我、偏好、导出、注销。"""

    def bus() -> CommandBus:
        """命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    async def run(scope: Scope, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """跑一条命令；没办成回 400 带理由。"""
        result = await bus().dispatch(scope, name, payload)
        if not result.ok:
            raise InvalidRequestError(result.reason or "没办成")
        return dict(result.data)

    @api.get("/me")
    async def me(scope: OwnerScope) -> dict[str, Any]:
        """当前主人的资料。"""
        return await _me(composer, scope)

    @api.put("/me/preferences")
    async def preferences(body: PreferencesBody, scope: OwnerScope) -> dict[str, Any]:
        """改偏好，回新的偏好。"""
        await run(scope, "owner.update_preferences", body.model_dump(exclude_none=True))
        return {"preferences": (await _me(composer, scope))["preferences"]}

    @api.post("/me/export", status_code=202)
    async def request_export(scope: OwnerScope) -> dict[str, Any]:
        """要一次导出。"""
        data = await run(scope, "owner.request_export", {})
        return {"export_id": data["export_id"]}

    @api.get("/me/export/{export_id}")
    async def export_status(export_id: str, scope: OwnerScope,
                            download: Annotated[int, Query()] = 0) -> Response:
        """导出状态；``?download=1`` 下载 zip。别人的或不存在的 404。"""
        runner = cast("ExportRunner", composer.port(ExportRunner))
        rows = [r for r in await runner.list_exports(scope) if r["export_id"] == export_id]
        if not rows:
            raise NotFoundError("没有这个导出")
        if not download:
            return JSONResponse(rows[0])
        data = await runner.download(scope, export_id)
        return Response(data, media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="xuanpu-export-{export_id}.zip"',
            "Cache-Control": "no-store"})

    @api.post("/me/delete", status_code=202)
    async def delete(body: DeleteBody, scope: OwnerScope) -> Response:
        """注销账号：改成注销中、会话全失效；清 cookie。"""
        await run(scope, "owner.delete_account", body.model_dump())
        response = JSONResponse({"status": "erasing"}, status_code=202)
        _clear_cookie(response, SESSION_COOKIE, _secure(composer))
        return response


def router(composer: Composer) -> APIRouter:
    """主人接口的全部路由。"""
    api = APIRouter()
    _auth_routes(api, composer)
    _oauth_routes(api, composer)
    _me_routes(api, composer)
    return api
