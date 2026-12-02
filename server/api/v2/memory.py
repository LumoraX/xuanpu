"""记忆的 HTTP 接口：管家记了什么——看、改、忘（W0b 契约第 9 节）。

三条接口只经组合根里的 ``CommandBus`` 端口办事（看走 ``query``，改与忘走 ``dispatch``），不碰记忆
上下文的内部；权限、闸门、撤回、留痕都在总线与命令处理函数里。

- ``GET /memory?subject=&q=&limit=&include_inactive=`` → 查询 ``memory.find``（``q`` 交给 ``text``）；
- ``PATCH /memory/{assertion_id}``：体 ``{"value": ...}`` → ``memory.correct``，``{"state": "verified"}``
  → ``memory.confirm``，``{"state": "retracted"}`` → ``memory.retract``；
- ``DELETE /memory/{assertion_id}`` → ``memory.forget``（真删，不能撤回）。

找不到或属于别的主人的 id 由应用的错误处理器转成 404，请求不合法转成 400。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from server.api.v2.forms import ScopeDep, result_json
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from server.composition import Composer

__all__ = ["router"]


class PatchBody(BaseModel):
    """改一条记忆的请求体：要么给新值，要么给新状态，两者只能给一个。

    多带字段、类型不对、状态不是 ``verified`` / ``retracted`` 一律 400（``invalid_request``）。
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    value: str | None = None
    state: Literal["verified", "retracted"] | None = None


def _patch_command(assertion_id: str, body: PatchBody) -> tuple[str, dict[str, Any]]:
    """请求体对应的命令名与入参；新值与新状态都给或都不给抛 ``InvalidRequestError``。"""
    if (body.value is None) == (body.state is None):
        raise InvalidRequestError("请求体里 value 与 state 必须给且只给一个")
    if body.value is not None:
        return "memory.correct", {"assertion_id": assertion_id, "new_value": body.value}
    name = "memory.confirm" if body.state == "verified" else "memory.retract"
    return name, {"assertion_id": assertion_id}


def router(composer: Composer) -> APIRouter:
    """记忆的三条接口。"""
    api = APIRouter()

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/memory")
    async def find(scope: ScopeDep, subject: Annotated[str | None, Query()] = None,
                   q: Annotated[str | None, Query()] = None,
                   limit: Annotated[int | None, Query()] = None,
                   include_inactive: Annotated[bool | None, Query()] = None) -> dict[str, Any]:
        """按主语与文字找断言；只把给了的参数交给查询（缺省值由查询自己定）。"""
        given = {"subject": subject, "text": q, "limit": limit,
                 "include_inactive": include_inactive}
        params = {k: v for k, v in given.items() if v is not None}
        result = await bus().query(scope, "memory.find", params)
        return {"assertions": result["assertions"]}

    @api.patch("/memory/{assertion_id}")
    async def patch(assertion_id: str, body: PatchBody, scope: ScopeDep) -> dict[str, Any]:
        """改正、证实或撤回一条；没有或不是自己的 404。"""
        name, payload = _patch_command(assertion_id, body)
        return result_json(await bus().dispatch(scope, name, payload))

    @api.delete("/memory/{assertion_id}")
    async def forget(assertion_id: str, scope: ScopeDep) -> dict[str, Any]:
        """忘掉一条（删干净，不能撤回）；没有或不是自己的 404。"""
        return result_json(await bus().dispatch(scope, "memory.forget",
                                                {"assertion_id": assertion_id}))

    return api
