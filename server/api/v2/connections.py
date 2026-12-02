"""连接的 HTTP 接口：列、连（含搜索两家）、授权回调、断开、定正本。

五条接口只经组合根里的 ``CommandBus`` 端口办事（命令走 ``dispatch``、总览走 ``query``），不碰连接
上下文的内部；权限、闸门、留痕都在总线里。连接或别的主人的号不存在由应用的错误处理器转成 404，
平台没配这一家转成 409。

浏览器绑定（计划取舍 9）：``start`` 生成随机值写进 HttpOnly、``SameSite=Lax``、
``Path=/v2/connections`` 的 Cookie ``xp_conn_nonce``（回调地址是 https 时带 ``Secure``），把它的
sha256 作为 ``browser_hash`` 交给 ``connections.connect``；回调读 Cookie 算哈希交给
``connections.complete``，处理完不论成败都清掉 Cookie。回调一律 303 跳回界面（取舍 8），
授权码、``state`` 与 Cookie 原值不写日志。
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from server.api.v2._body import json_payload
from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError, NotFoundError, PlatformError

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.commands import CommandResult
    from server.kernel.config_sections.connections import ConnectionsSection
    from server.kernel.scope import Scope

__all__ = ["NONCE_COOKIE", "router"]

logger = logging.getLogger(__name__)

NONCE_COOKIE = "xp_conn_nonce"
COOKIE_PATH = "/v2/connections"
OAUTH_PROVIDERS = frozenset({"google", "feishu"})


class StartBody(BaseModel):
    """连 Google、飞书的请求体（可省）：要加的能力，不给用默认或已授权的。"""

    model_config = ConfigDict(extra="forbid")

    capabilities: list[str] | None = None


class SearchKeyBody(BaseModel):
    """另接一家搜索的请求体：API 密钥。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    api_key: str = Field(min_length=1)


class NoBody(BaseModel):
    """不收任何字段的请求体。"""

    model_config = ConfigDict(extra="forbid")


class PrimaryBody(BaseModel):
    """定正本的请求体；``connection_id`` 为 null 表示用玄圃自己的一份。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["calendar", "todo", "contact"]
    connection_id: str | None


def _parse[M: BaseModel](model: type[M], payload: dict[str, Any]) -> M:
    """按请求体模型校验；不合法抛 ``InvalidRequestError``（400）。"""
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        fields = "、".join(".".join(str(p) for p in e["loc"]) or "请求体" for e in exc.errors())
        raise InvalidRequestError(f"请求体不合法：{fields}") from exc


def browser_hash(nonce: str) -> str:
    """Cookie 随机值的 sha256 十六进制。"""
    return hashlib.sha256(nonce.encode("utf-8")).hexdigest()


def error_reason(error: str) -> str:
    """对方回调里的 ``error`` 归成给界面的原因。"""
    if "admin" in error:
        return "admin_approval"
    if error == "access_denied":
        return "denied"
    return "failed"


def _landing(result: CommandResult) -> dict[str, str]:
    """``connections.complete`` 的结果转成跳回界面的查询串。

    没办成且没有判定号是尝试无效（过期、用掉、换了浏览器或主人、对方拒了授权码）：``expired``；
    闸门没放行：``failed``。
    """
    if result.ok:
        query = {"status": "connected", "connection": str(result.data["connection_id"])}
        if result.data["ask_primary"]:
            query["ask_primary"] = ",".join(result.data["ask_primary"])
        return query
    return {"status": "error", "reason": "expired" if result.decision_id is None else "failed"}


async def start_search(bus: CommandBus, scope: Scope, provider: str,
                       payload: dict[str, Any]) -> dict[str, Any]:
    """搜索两家没有回调：直接改搜索设置（``search-key`` 要 API 密钥，``search-model`` 不收字段）。"""
    command: dict[str, Any] = {"enabled": True, "provider": provider}
    if provider == "search-key":
        command["api_key"] = _parse(SearchKeyBody, payload).api_key
    else:
        _parse(NoBody, payload)
    return result_json(await bus.dispatch(scope, "connections.set_search", command))


async def _abandon(bus: CommandBus, scope: Scope, provider: str, *, state: str,
                   error: str) -> None:
    """对方回了 ``error``：经命令总线把这次授权尝试作废（不换令牌）；办不成只记类型，照常跳回。"""
    try:
        await bus.dispatch(scope, "connections.complete", {
            "provider": provider, "code": "", "state": state, "error": error[:200]})
    except PlatformError as exc:
        logger.warning("%s 的授权尝试没作废成（%s），过期后由下一次发起清掉", provider,
                       type(exc).__name__)


async def complete_callback(bus: CommandBus, scope: Scope, provider: str, *, code: str | None,
                            state: str | None, error: str | None,
                            nonce: str | None) -> dict[str, str]:
    """回调要办的事，交回跳回界面的查询串；任何 ``PlatformError`` 都落成「没连上」，不变 500。"""
    if error is not None:
        if state:
            await _abandon(bus, scope, provider, state=state, error=error)
        return {"status": "error", "reason": error_reason(error)}
    if not code or not state:
        return {"status": "error", "reason": "failed"}
    try:
        result = await bus.dispatch(scope, "connections.complete", {
            "provider": provider, "code": code, "state": state,
            "browser_hash": None if nonce is None else browser_hash(nonce)})
    except PlatformError as exc:
        # 对方不可用、平台没配好等：如实跳回「没连上」，原因只记类型，不记授权码
        logger.warning("%s 的授权回调没办成（%s）", provider, type(exc).__name__)
        return {"status": "error", "reason": "failed"}
    return _landing(result)


def _redirect_base(composer: Composer) -> str | None:
    """回调地址的根：本线配置段写了用它，否则用平台的 ``server.public_url``（同组合根）。"""
    section = cast("ConnectionsSection", composer.config_section("connections"))
    try:
        public_url = composer.server.public_url
    except RuntimeError:
        # 只有测试里的组合根没有完整配置：此时只认本段自己写的回调地址
        return section.redirect_base_url
    return section.with_public_url(public_url).redirect_base_url


def router(composer: Composer) -> APIRouter:
    """连接的五条接口。"""
    api = APIRouter()
    section = cast("ConnectionsSection", composer.config_section("connections"))
    secure = (_redirect_base(composer) or "").startswith("https://")

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/connections")
    async def listing(scope: ScopeDep) -> dict[str, Any]:
        """总览：每个连接的能力、各类正本、搜索设置（不含任何密钥）。"""
        result: dict[str, Any] = await bus().query(scope, "connections.list", {})
        return result

    @api.post("/connections/{provider}/start")
    async def start(provider: str, request: Request, response: Response,
                    scope: ScopeDep) -> dict[str, Any]:
        """开始连一家：Google、飞书回授权地址并写 Cookie；搜索两家直接生效；别的 404。"""
        payload = await json_payload(request)
        if provider in ("search-model", "search-key"):
            return await start_search(bus(), scope, provider, payload)
        if provider not in OAUTH_PROVIDERS:
            raise NotFoundError(f"没有 {provider} 这一家")
        body = _parse(StartBody, payload)
        nonce = secrets.token_urlsafe(32)
        result = await bus().dispatch(scope, "connections.connect", {
            "provider": provider, "capabilities": body.capabilities,
            "browser_hash": browser_hash(nonce)})
        if result.ok:
            response.set_cookie(NONCE_COOKIE, nonce, max_age=section.attempt_ttl_seconds,
                                path=COOKIE_PATH, secure=secure, httponly=True, samesite="lax")
        return result_json(result)

    @api.get("/connections/{provider}/callback")
    async def callback(provider: str, request: Request, scope: ScopeDep,
                       code: Annotated[str | None, Query()] = None,
                       state: Annotated[str | None, Query()] = None,
                       error: Annotated[str | None, Query()] = None) -> RedirectResponse:
        """对方授权后跳回这里：办完 303 跳回界面，清掉 Cookie。"""
        if provider not in OAUTH_PROVIDERS:
            raise NotFoundError(f"{provider} 没有授权回调")
        query = await complete_callback(bus(), scope, provider, code=code, state=state,
                                        error=error, nonce=request.cookies.get(NONCE_COOKIE))
        redirect = RedirectResponse(f"{section.return_path}?{urlencode(query)}",
                                    status_code=303)
        redirect.delete_cookie(NONCE_COOKIE, path=COOKIE_PATH, secure=secure, httponly=True,
                               samesite="lax")
        return redirect

    @api.delete("/connections/{connection_id}")
    async def disconnect(connection_id: str, scope: ScopeDep) -> dict[str, Any]:
        """断开：对方能撤销的撤销，删本地密钥；不是自己的 404。"""
        return result_json(await bus().dispatch(scope, "connections.disconnect",
                                                {"connection_id": connection_id}))

    @api.put("/connections/primary")
    async def primary(body: PrimaryBody, scope: ScopeDep) -> dict[str, Any]:
        """定某一类以哪个连接为准；连接不是自己的 404。"""
        return result_json(await bus().dispatch(scope, "connections.set_primary",
                                                body.model_dump()))

    return api
