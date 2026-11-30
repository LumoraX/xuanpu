"""``/v2`` 路由共用的依赖。

``require_scope`` 现在是假的：只在 ``v1.test_auth`` 为真时认请求头 ``X-Test-Owner`` 里的主人 id，
经组合根里的 ``ScopeIssuer`` 签发主人本人的作用域；否则一律 401。主人与账号线（L1）接上真的登录后
替换它，各路由的写法不用变。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from fastapi import Request  # noqa: TC002 —— FastAPI 运行时按标注认出请求对象

from server.kernel.errors import AuthenticationError
from server.kernel.scope import OwnerId, ScopeIssuer

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.scope import Scope

__all__ = ["TEST_OWNER_HEADER", "composer_of", "require_scope"]

TEST_OWNER_HEADER = "X-Test-Owner"


def composer_of(request: Request) -> Composer:
    """取 ``mount`` 时挂在应用上的组合根。"""
    composer: Composer = request.app.state.v2_composer
    return composer


async def require_scope(request: Request) -> Scope:
    """认出请求的主人，签发主人本人的作用域；认不出抛 ``AuthenticationError``（401）。"""
    composer = composer_of(request)
    if not composer.v1.test_auth:
        raise AuthenticationError("第一版的登录还没有接上")
    owner = request.headers.get(TEST_OWNER_HEADER, "").strip()
    if not owner:
        raise AuthenticationError(f"缺少请求头 {TEST_OWNER_HEADER}")
    issuer = cast("ScopeIssuer", composer.port(ScopeIssuer))
    return await issuer.owner(OwnerId(owner))
