"""``/v2`` 路由共用的依赖：真的 ``require_scope``（主人线 L1）。

认请求的主人，按下面的顺序，第一个有凭据的为准：

1. 带 ``xp_session`` cookie：同名 cookie 不止一个按无效；没配 ``public_url`` 不认 cookie；写请求先过
   ``check_cookie_request``（防跨站请求伪造，只看请求的形状、不查库）；``OwnerAccounts.authenticate``
   每次查库，认出会话就放进 ``current_session``（命令处理函数从那里读当前会话），再经
   ``ScopeIssuer.owner`` 签发主人本人的作用域；
2. ``v1.test_auth`` 开着且带 ``X-Test-Owner``：只给测试用，同样经 ``ScopeIssuer`` 签发；只认本机
   直连的请求（对端是回环地址、没有转发头），配置检查之外再在请求时守一道；
3. ``v1.owner.accept_legacy_session`` 开着且带旧登录 cookie：``LegacySessions.owner_for`` 认出主人，
   写请求同样过 ``check_cookie_request``；
4. 都没有：401。

端口都在请求时才取（``composer.port``）：``/v2`` 的路由在没接主人线的假组合里也挂着，没有凭据的
请求不碰任何主人线的服务。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, cast

from fastapi import Depends, Request  # noqa: TC002 —— FastAPI 运行时按标注认出请求对象

from server.kernel.config import LOOPBACK_HOSTS
from server.kernel.errors import AuthenticationError
from server.kernel.owner.accounts import OwnerAccounts
from server.kernel.owner.identity.cookies import (
    check_cookie_request,
    cookie_values,
    read_login_cookie,
)
from server.kernel.owner.legacy import LegacySessions
from server.kernel.owner.session_context import CurrentSession, current_session
from server.kernel.scope import OwnerId, OwnerInactive, Scope, ScopeIssuer

if TYPE_CHECKING:
    from fastapi import Response

    from server.composition import Composer
    from server.kernel.config_sections.owner import OwnerSection
    from server.kernel.owner.accounts import SignedIn

__all__ = [
    "SESSION_COOKIE",
    "TEST_OWNER_HEADER",
    "OwnerScope",
    "composer_of",
    "require_scope",
    "set_session_cookie",
]

TEST_OWNER_HEADER = "X-Test-Owner"
_FORWARD_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip")
"""出现任何一个就说明请求经过了代理。"""
SESSION_COOKIE = "xp_session"
"""``/v2`` 登录会话的 cookie 名。"""


def set_session_cookie(response: Response, signed_in: SignedIn, *, secure: bool) -> None:
    """写 ``/v2`` 会话 cookie：HttpOnly、SameSite=Lax、Path=/，有效期同会话。

    ``/v2`` 的登录接口与桌面接力换取（``server/api/desktop_login.py``）都经这里写，不各写一份。
    """
    response.set_cookie(SESSION_COOKIE, signed_in.token, max_age=signed_in.max_age, path="/",
                        secure=secure, httponly=True, samesite="lax")


def composer_of(request: Request) -> Composer:
    """取 ``mount`` 时挂在应用上的组合根。"""
    composer: Composer = request.app.state.v2_composer
    return composer


def _check_csrf(request: Request, composer: Composer) -> None:
    """cookie 认证的请求过防跨站检查；没配 ``public_url`` 不认 cookie（调用方已挡住）。"""
    origin = composer.server.public_url
    if origin is None:
        raise AuthenticationError("没有配置 public_url，不认登录 cookie")
    check_cookie_request(request.method, request.headers, public_origin=origin)


async def _issue(composer: Composer, owner_id: OwnerId) -> Scope:
    """经 ``ScopeIssuer`` 签发主人本人的作用域；主人不可用按 401。"""
    issuer = cast("ScopeIssuer", composer.port(ScopeIssuer))
    try:
        return await issuer.owner(owner_id)
    except OwnerInactive:
        raise AuthenticationError("账号不可用") from None


async def _from_session(request: Request, composer: Composer, tokens: list[str]) -> Scope:
    """``xp_session`` 认人：认不出一律 401。"""
    if len(tokens) != 1 or composer.server.public_url is None:
        raise AuthenticationError("凭据无效")
    _check_csrf(request, composer)
    accounts = cast("OwnerAccounts", composer.port(OwnerAccounts))
    found = await accounts.authenticate(tokens[0])
    if found is None:
        raise AuthenticationError("凭据无效")
    session, owner = found
    current_session.set(CurrentSession(session.token_hash, session.created_at))
    return await _issue(composer, owner.owner_id)


async def _from_legacy(request: Request, composer: Composer) -> Scope | None:
    """旧 ``/v1`` 登录 cookie 认人；没开、没带返回 None，带了认不出 401。"""
    section = cast("OwnerSection", composer.config_section("owner"))
    if not section.accept_legacy_session or composer.server.public_url is None:
        return None
    legacy = cast("LegacySessions", composer.port(LegacySessions))
    token = read_login_cookie(request.headers.getlist("cookie"), name=legacy.cookie_name())
    if token is None:
        return None
    _check_csrf(request, composer)
    owner_id = await legacy.owner_for(token)
    if owner_id is None:
        raise AuthenticationError("凭据无效")
    return await _issue(composer, owner_id)


async def require_scope(request: Request) -> Scope:
    """认出请求的主人，签发主人本人的作用域；认不出抛 ``AuthenticationError``（401）。"""
    composer = composer_of(request)
    # 每个请求先清掉上一个请求在同一上下文里留下的会话，再按本次凭据设置
    current_session.set(None)
    tokens = cookie_values(request.headers.getlist("cookie"), name=SESSION_COOKIE)
    if tokens:
        return await _from_session(request, composer, tokens)
    owner = request.headers.get(TEST_OWNER_HEADER, "").strip()
    if composer.v1.test_auth and owner and _direct_local(request):
        return await _issue(composer, OwnerId(owner))
    legacy = await _from_legacy(request, composer)
    if legacy is not None:
        return legacy
    raise AuthenticationError("请先登录")


def _direct_local(request: Request) -> bool:
    """请求是否本机直连：对端是回环地址，且没有任何转发头。

    反向代理监听在 127.0.0.1 时，互联网来的请求在这里看也是回环地址；带转发头的就当作经过了
    代理，不认测试请求头。
    """
    if any(name in request.headers for name in _FORWARD_HEADERS):
        return False
    client = request.client
    return client is not None and client.host in LOOPBACK_HOSTS


OwnerScope = Annotated[Scope, Depends(require_scope)]
"""路由里要主人的作用域：``scope: OwnerScope``。"""
