"""第一版 /v2 的假服务：形状照主干（http-api.md 第一版接口），主干上还没有的照 W0b 第 9 节。

内存状态，读 ``fixtures/*.json``。

它也托管 ``/assets/**`` 与主壳页面（``/``、``/login``、``/signup``、``/setup``、``/verify-email``、
``/reset-password``、``/more/*``、``/me/*`` 都回
``<static_dir>/v1/index.html``，带防嵌入头），行为测试与真浏览器验收都对着它跑。

- Python 测试：``httpx.AsyncClient(transport=httpx.ASGITransport(app=...))``，不监听端口；
  ASGITransport 要等响应写完才交回，所以测事件流时给 ``stream_idle_exit``，让流空闲一阵就收；
- 单独起：``python -m tests.web.v1.mock_v2 --port 8765 [--messages 2000] [--real-clock] [--v2]``；
  ``--v2`` 挂上第二版各线的假路由（``tests/web/v2/mock_lines.py``，经 ``extra_routes`` 钩子）；
- ``POST /__mock/config``（JSON）运行时改 ``ack_delay``、``reply_delay``、``overview``，只给验收用；
- 演示账号：``me.json`` 里的邮箱，口令 ``DEMO_PASSWORD``；开通链接 ``/setup#token=setup-demo``、
  邀请链接 ``/signup#token=invite-demo``（各用一次）；「发出」的邮件在 ``GET /__mock/outbox``；
- 带 ``xp_session`` 的写请求要带 ``X-Requested-By: xuanpu``，否则 403 ``csrf_rejected``（同真服务）。
"""

from __future__ import annotations

import argparse
import mimetypes
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tests.web.v1 import _mock_auth, _mock_bus, _mock_links, _mock_settings, _mock_talk
from tests.web.v1._mock_state import (
    DEFAULT_BASE,
    DEMO_PASSWORD,
    SESSION_COOKIE,
    MockClock,
    MockConfig,
    MockError,
    MockState,
    error_response,
    json_object,
    mock_of,
)
from web import static_dir as default_static_dir

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from starlette.routing import BaseRoute
    from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["DEMO_PASSWORD", "create_app", "main"]

FIXTURES_DIR = Path(__file__).with_name("fixtures")
SHELL_PATHS = ("/", "/login", "/signup", "/setup", "/verify-email", "/reset-password", "/more",
               "/more/{rest:path}", "/me", "/me/{rest:path}")
ANTI_EMBED = {"X-Frame-Options": "DENY", "Content-Security-Policy": "frame-ancestors 'none'"}
CONFIG_KEYS = frozenset({"ack_delay", "reply_delay", "overview"})


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
REQUESTED_BY = "xuanpu"
"""防跨站请求伪造：带登录 cookie 的写请求必须带 ``X-Requested-By: xuanpu``。"""

PUBLIC_AUTH = ("/v2/auth/signup", "/v2/auth/login", "/v2/auth/verify-email",
               "/v2/auth/password/", "/v2/auth/oauth/")
"""不要登录的 ``/v2/auth/*``（退出不在其中：带会话时照样过防跨站检查）。"""


def _csrf_checked(method: str, path: str) -> bool:
    """这次请求带着登录 cookie 时要不要过防跨站检查：认会话的写请求、退出、POST 发起第三方登录。"""
    if method in SAFE_METHODS:
        return False
    if path.startswith("/v2/auth/oauth/") and path.endswith("/start"):
        return True
    return not path.startswith(PUBLIC_AUTH)


class RequireSession:
    """与真服务同序：带 ``xp_session`` 的写请求先过防跨站检查（缺头 403 ``csrf_rejected``），
    再看会话——``/v2/auth/*`` 之外的 ``/v2/*`` 没有有效会话一律 401（错误信封）。
    """

    def __init__(self, app: ASGIApp, state: MockState) -> None:
        """包住下游应用。"""
        self.app = app
        self.state = state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """检查会话 cookie。"""
        path = scope.get("path", "")
        response = None
        if scope["type"] == "http" and path.startswith("/v2/"):
            request = Request(scope)
            token = request.cookies.get(SESSION_COOKIE)
            if (token is not None and _csrf_checked(request.method, path)
                    and request.headers.get("X-Requested-By") != REQUESTED_BY):
                response = error_response(403, "csrf_rejected",
                                          "cookie-authenticated writes need X-Requested-By: xuanpu")
            elif not path.startswith("/v2/auth/") and token not in self.state.sessions:
                response = error_response(401, "unauthenticated", "not signed in")
        if response is not None:
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


async def shell_page(request: Request) -> Response:
    """主壳页面：请求时读 ``v1/index.html``，带防嵌入头；文件还没有时 404。"""
    index = anyio.Path(request.app.state.static_dir) / "v1" / "index.html"
    if not await index.is_file():
        raise MockError(404, "not_found", "v1/index.html is missing")
    return Response(await index.read_bytes(), media_type="text/html; charset=utf-8",
                    headers=ANTI_EMBED)


async def asset(request: Request) -> Response:
    """``/assets/<路径>`` 读静态目录；越出目录或没有 404。"""
    root = await anyio.Path(request.app.state.static_dir).resolve()
    target = await (root / request.path_params["path"]).resolve()
    if not target.is_relative_to(root) or not await target.is_file():
        raise MockError(404, "not_found", "asset not found")
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if media_type.startswith("text/") or media_type == "application/javascript":
        media_type += "; charset=utf-8"
    return Response(await target.read_bytes(), media_type=media_type,
                    headers={"Cache-Control": "no-cache"})


async def mock_config(request: Request) -> Response:
    """运行时改节奏：只认 ``ack_delay``、``reply_delay``（非负秒数）与 ``overview``。"""
    config = mock_of(request).config
    body = await json_object(request)
    unknown = set(body) - CONFIG_KEYS
    if unknown:
        raise MockError(400, "invalid_request", f"unknown keys {sorted(unknown)}")
    for key in ("ack_delay", "reply_delay"):
        if key in body:
            value = body[key]
            if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
                raise MockError(400, "invalid_request", f"{key} must be a non-negative number")
            setattr(config, key, float(value))
    if "overview" in body:
        if body["overview"] not in ("normal", "unavailable"):
            raise MockError(400, "invalid_request", "overview must be normal or unavailable")
        config.overview = body["overview"]
    return JSONResponse({"ack_delay": config.ack_delay, "reply_delay": config.reply_delay,
                         "overview": config.overview})


async def mock_outbox(request: Request) -> Response:
    """假服务「发出」的邮件（验证、重设链接），只给验收与测试用。"""
    return JSONResponse({"mail": mock_of(request).outbox})


async def _mock_error(request: Request, exc: Exception) -> Response:
    """``MockError`` 转错误信封。"""
    assert isinstance(exc, MockError)
    return error_response(exc.status, exc.code, exc.message)


async def _http_error(request: Request, exc: Exception) -> Response:
    """路由没找到、方法不对之类也用错误信封。"""
    assert isinstance(exc, HTTPException)
    code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
    return error_response(exc.status_code, code, str(exc.detail))


def routes() -> list[Route]:
    """全部路由：/v2 各组、主壳页面、静态资源、假服务配置。"""
    return [
        *_mock_auth.routes(), *_mock_talk.routes(), *_mock_bus.routes(),
        *_mock_settings.routes(), *_mock_links.routes(),
        *(Route(path, shell_page, methods=["GET"]) for path in SHELL_PATHS),
        Route("/assets/{path:path}", asset, methods=["GET"]),
        Route("/__mock/config", mock_config, methods=["POST"]),
        Route("/__mock/outbox", mock_outbox, methods=["GET"]),
    ]


def create_app(*, fixtures_dir: Path = FIXTURES_DIR, static_dir: Path | None = None,
               reply_delay: float = 0.2, ack_delay: float = 0.2, messages: int = 2000,
               keepalive: float = 15.0, stream_idle_exit: float | None = None,
               clock_base: datetime | None = DEFAULT_BASE,
               extra_routes: Callable[[MockState], Sequence[BaseRoute]] | None = None,
               ) -> Starlette:
    """造一个假服务。

    Args:
        fixtures_dir: 夹具目录。
        static_dir: 静态目录（主壳页面在它的 ``v1/index.html``）；默认 ``web.static_dir()``。
        reply_delay: 回执之后多久写进真正的回复。
        ack_delay: 发消息后多久回执。
        messages: 预置的历史条数。
        keepalive: 流空闲多久发一行保活。
        stream_idle_exit: 流空闲多久自己收口；None 表示一直挂着（只在测试里给）。
        clock_base: 假时钟起点；None 用真实时间。
        extra_routes: 挂载钩子：拿到摆好夹具的状态，交回要排在第一版路由之前的路由
            （同一路径先到先得，可覆盖第一版的处理）；第二版界面的假路由经它挂上。
    """
    config = MockConfig(ack_delay=ack_delay, reply_delay=reply_delay, keepalive=keepalive,
                        stream_idle_exit=stream_idle_exit)
    state = MockState(fixtures_dir=fixtures_dir, config=config, clock=MockClock(clock_base),
                      message_total=messages)
    state.load()
    handlers: dict[Any, Any] = {MockError: _mock_error, HTTPException: _http_error}
    extra = list(extra_routes(state)) if extra_routes is not None else []
    app = Starlette(routes=[*extra, *routes()], exception_handlers=handlers)
    app.state.mock = state
    app.state.static_dir = static_dir or default_static_dir()
    app.add_middleware(RequireSession, state=state)
    return app


def main(argv: list[str] | None = None) -> None:
    """命令行：用 uvicorn 起假服务。"""
    import uvicorn

    parser = argparse.ArgumentParser(description="xuanpu /v2 mock server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--messages", type=int, default=2000)
    parser.add_argument("--ack-delay", type=float, default=0.2)
    parser.add_argument("--reply-delay", type=float, default=0.2)
    parser.add_argument("--real-clock", action="store_true", help="use wall-clock time")
    parser.add_argument("--v2", action="store_true", help="mount the second-version line routes")
    args = parser.parse_args(argv)
    extra = None
    if args.v2:
        # 只在命令行开第二版时才引入第二版假路由，第一版的测试不依赖它
        from tests.web.v2.mock_lines import extra_routes

        extra = extra_routes("v2")
    app = create_app(messages=args.messages, ack_delay=args.ack_delay,
                     reply_delay=args.reply_delay,
                     clock_base=None if args.real_clock else DEFAULT_BASE, extra_routes=extra)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
