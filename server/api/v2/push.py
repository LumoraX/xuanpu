"""浏览器推送的 HTTP 接口（N6 设计稿第 4 节，契约稿第 13.1 节）。

- ``GET /v2/push/key``：``{public_key, enabled}``（``enabled`` 是主人的 ``push_enabled``）；
- ``GET /v2/push/subscriptions``：``{subscriptions: [...]}``（查询 ``notify.push_subscriptions``）；
- ``POST /v2/push/subscriptions``：``{endpoint, keys: {p256dh, auth}, ua_hint?}`` → 201 ``{id}``，同一
  endpoint 再来 200 同一 ``id``；不合格 400 ``push_endpoint_invalid``。订阅的建立是设备登记（同登录
  会话），不进命令总线（契约稿第 15.3 节第 4 问）；
- ``DELETE /v2/push/subscriptions/{id}`` → 命令 ``notify.remove_push_subscription``，204；没有 404；
- ``POST /v2/push/receipts``：``{d, s}`` → 204；同一 ``(d, s)`` 再来仍 204、不改第一次的时间；未登录
  401，不是本主人的投递或订阅 404（度量记录，不进命令总线）；
- ``GET /v2/push/sw.js``：``web/static/v1/sw.js`` 原样，头 ``Service-Worker-Allowed: /``、
  ``Content-Type: text/javascript; charset=utf-8``、``Cache-Control: no-cache``；不要登录。

段不生效、或组合模块因缺联系地址没交出 ``PushHandle`` 时交回空路由，由 ``/v2`` 的兜底一律 404。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import anyio
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from server.api.v2._v2 import v2_active
from server.api.v2.forms import ScopeDep  # noqa: TC001 —— FastAPI 运行时按标注解析依赖
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.notify.push.forms import LIST, REMOVE
from server.kernel.notify.push.receipts import record_receipt
from server.kernel.notify.push.service import PushHandle
from server.kernel.notify.push.subscriptions import PushEndpointInvalid
from server.kernel.storage.ports import Storage
from web import static_dir

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["SW_HEADERS", "router"]

SW_HEADERS = {"Service-Worker-Allowed": "/", "Content-Type": "text/javascript; charset=utf-8",
              "Cache-Control": "no-cache"}
"""``sw.js`` 的三个头（契约稿第 13.1 节，逐字）。"""


class _Keys(BaseModel):
    """浏览器订阅的两把钥匙。"""

    model_config = ConfigDict(extra="forbid")

    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class SubscribeBody(BaseModel):
    """``POST /v2/push/subscriptions`` 的请求体。"""

    model_config = ConfigDict(extra="forbid")

    endpoint: str = Field(max_length=2048)
    keys: _Keys
    ua_hint: str | None = Field(default=None, max_length=400)


class ReceiptBody(BaseModel):
    """``POST /v2/push/receipts`` 的请求体：投递号与订阅号。"""

    model_config = ConfigDict(extra="forbid")

    d: str = Field(min_length=1, max_length=200)
    s: str = Field(min_length=1, max_length=64)


async def _json(request: Request) -> Any:
    """读 JSON；不是 JSON 抛 ``ValueError``。"""
    return await request.json()


def router(composer: Composer) -> APIRouter:
    """推送的六条接口；段不生效或推送没开交回空路由。"""
    api = APIRouter()
    if not v2_active(composer, "push") or PushHandle not in composer.ports():
        return api
    handle = cast("PushHandle", composer.port(PushHandle))

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/push/key")
    async def key(scope: ScopeDep) -> dict[str, Any]:
        """浏览器订阅要的公钥与主人的总开关；钥匙还没就绪 404。"""
        public_key = handle.get().public_key
        if public_key is None:
            raise NotFoundError("推送还没就绪")
        view = await bus().query(scope, "notify.settings", {})
        return {"public_key": public_key, "enabled": bool(view["push_enabled"])}

    @api.get("/push/subscriptions")
    async def list_subscriptions(scope: ScopeDep) -> Any:
        """这位主人登记的设备（不含 endpoint 全文与钥匙）。"""
        return await bus().query(scope, LIST, {})

    @api.post("/push/subscriptions")
    async def subscribe(request: Request, scope: ScopeDep) -> JSONResponse:
        """登记这台浏览器；新的 201，同一 endpoint 重来 200 同一个号。"""
        try:
            body = SubscribeBody.model_validate(await _json(request))
        except (ValueError, ValidationError) as exc:
            raise PushEndpointInvalid("推送订阅的格式不对") from exc
        got = await handle.get().subscriptions.register(
            scope, endpoint=body.endpoint, p256dh=body.keys.p256dh, auth=body.keys.auth,
            ua_hint=body.ua_hint)
        return JSONResponse({"id": got.subscription_id}, status_code=201 if got.created else 200)

    @api.delete("/push/subscriptions/{subscription_id}")
    async def unsubscribe(subscription_id: str, scope: ScopeDep) -> Response:
        """删一台（经命令总线，主人本人）；没有 404。"""
        result = await bus().dispatch(scope, REMOVE, {"subscription_id": subscription_id})
        if not result.ok:
            raise NotFoundError(result.reason or "没有这台设备")
        return Response(status_code=204)

    @api.post("/push/receipts")
    async def receipt(request: Request, scope: ScopeDep) -> Response:
        """Service Worker 收到推送后的回执：只记第一次，用服务端时钟。"""
        try:
            body = ReceiptBody.model_validate(await _json(request))
        except (ValueError, ValidationError) as exc:
            raise InvalidRequestError("回执的格式不对") from exc
        storage = cast("Storage", composer.port(Storage))
        push = handle.get()
        await record_receipt(storage, scope, body.d, body.s, push.now())
        return Response(status_code=204)

    @api.get("/push/sw.js")
    async def service_worker() -> Response:
        """Service Worker 脚本：原样交出，作用域放宽到整站。"""
        content = await anyio.Path(static_dir() / "v1" / "sw.js").read_bytes()
        return Response(content=content, headers=SW_HEADERS)

    return api
