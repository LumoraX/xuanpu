"""第一版接口 ``/v2``：路由自动发现与开关（规范第 9、10 节）。

``mount(app, composer)`` 在 ``create_app`` 的现有路由之后调用：

- 开关开着时，按文件名顺序找本包里的模块（不含以 ``_`` 开头的与 ``deps``），调它的
  ``router(composer) -> APIRouter``，挂在 ``/v2`` 前缀下——路由里写 ``/forms``，对外是 ``/v2/forms``；
- 最后挂一条兜底：``/v2`` 与 ``/v2/…`` 下没匹配上的路径与方法一律 404。开关关着时只有这条兜底，
  所以 ``/v2`` 下任何路径、任何方法都是 404，不靠每条路由自己查开关。

各线加 ``server/api/v2/<名字>.py`` 即可，不改本文件与 ``server/api/app.py``。
"""

from __future__ import annotations

import importlib
import logging
import pkgutil
from typing import TYPE_CHECKING

from starlette.responses import JSONResponse
from starlette.routing import Route

if TYPE_CHECKING:
    from fastapi import FastAPI
    from starlette.types import Receive, Scope, Send

    from server.composition import Composer

__all__ = ["mount", "route_modules"]

logger = logging.getLogger(__name__)

_HELPERS = frozenset({"deps"})
"""本包里不是路由的辅助模块。"""


def route_modules() -> list[str]:
    """本包里的路由模块，按文件名顺序。"""
    return [f"{__name__}.{m.name}"
            for m in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name)
            if not m.name.startswith("_") and m.name not in _HELPERS]


class _NotFound:
    """``/v2`` 兜底：任何方法（含 TRACE、PROPFIND 与自定义方法）都回 404。

    写成 ASGI 应用而不是函数：Starlette 只有对函数端点才按方法过滤，ASGI 应用端点不限方法。
    """

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """回标准错误信封的 404。"""
        response = JSONResponse({"error": {"code": "not_found", "message": "没有这个接口"}},
                                status_code=404)
        await response(scope, receive, send)


def mount(app: FastAPI, composer: Composer) -> None:
    """挂上 ``/v2``：开关开着时挂各模块的路由，最后挂 404 兜底。

    ``v1.test_auth`` 开着时记一条 WARNING：它不验任何凭据。

    Raises:
        TypeError: 路由模块没有 ``router(composer)``。
    """
    app.state.v2_composer = composer
    if composer.v1.test_auth:
        logger.warning("v1.test_auth 开着：/v2 认请求头 X-Test-Owner，不验任何凭据——"
                       "只许用于测试，正式部署必须关掉")
    if composer.enabled:
        for path in route_modules():
            module = importlib.import_module(path)
            factory = getattr(module, "router", None)
            if factory is None:
                raise TypeError(f"路由模块 {path} 没有 router(composer) 函数")
            app.include_router(factory(composer), prefix="/v2")
    # 兜底放在最后：上面的路由先匹配，匹配不上（含方法不对）的都落到这里
    for path in ("/v2", "/v2/{rest:path}"):
        app.router.routes.append(Route(path, _NotFound(), include_in_schema=False))
