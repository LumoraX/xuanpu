"""记忆的 HTTP 接口：管家记了什么——看、改、忘（W0b 契约第 9 节）。

三条接口只经组合根里的 ``CommandBus`` 端口办事（看走 ``query``，改与忘走 ``dispatch``），不碰记忆
上下文的内部；权限、闸门、撤回、留痕都在总线与命令处理函数里。

- ``GET /memory?subject=&q=&limit=&include_inactive=`` → 查询 ``memory.find``（``q`` 交给 ``text``）；
- ``PATCH /memory/{assertion_id}``：体 ``{"value": ...}`` → ``memory.correct``，``{"state": "verified"}``
  → ``memory.confirm``，``{"state": "retracted"}`` → ``memory.retract``；
- ``DELETE /memory/{assertion_id}`` → ``memory.forget``（真删，不能撤回）。

第二版 ``relation_map`` 段生效时另有三条（N5，契约稿第 13.1 节）；段关着时不登记，由 ``/v2`` 的兜底 404：

- ``GET /memory/related?entity_id=|q=&hops=2&limit=20`` → 查询 ``memory.related``（``{relations, semantic}``；
  两个都给或都不给 400）；
- ``GET /memory/contradictions?subject=&state=open|resolved|all`` → 查询 ``memory.contradictions``；
- ``GET /memory/semantic`` → 查询 ``memory.semantic_status``。

找不到或属于别的主人的 id 由应用的错误处理器转成 404，请求不合法转成 400。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from server.api.v2._v2 import v2_active
from server.api.v2.forms import ScopeDep, result_json
from server.contexts.steward.api import ReorganizeAction, ReorganizeApi
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError, PlatformError
from server.kernel.models.ports import ModelNotConfigured

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.composition import Composer

__all__ = ["router"]


class PatchBody(BaseModel):
    """改一条记忆的请求体：要么给新值，要么给新状态，两者只能给一个。

    多带字段、类型不对、状态不是 ``verified`` / ``retracted`` 一律 400（``invalid_request``）。
    """

    model_config = ConfigDict(extra="forbid", strict=True)

    value: str | None = None
    state: Literal["verified", "retracted"] | None = None


class ReorganizePlanBody(BaseModel):
    """生成信息整理预览方案的请求体：允许主人输入自定义提示词，并可选限定单个目标实体。"""

    model_config = ConfigDict(extra="forbid")

    instruction: str = Field("", max_length=2000)
    entity_id: str | None = None


class ReorganizeApplyBody(BaseModel):
    """确认执行选定整理动作的请求体。"""

    model_config = ConfigDict(extra="forbid")

    actions: list[ReorganizeAction] = Field(default_factory=list)


class _ReorganizeUnavailable(PlatformError):
    """整理服务未启用或模型未配置时返回 503。"""

    code = "reorganize_unavailable"
    status = 503


def _patch_command(assertion_id: str, body: PatchBody) -> tuple[str, dict[str, Any]]:
    """请求体对应的命令名与入参；新值与新状态都给或都不给抛 ``InvalidRequestError``。"""
    if (body.value is None) == (body.state is None):
        raise InvalidRequestError("请求体里 value 与 state 必须给且只给一个")
    if body.value is not None:
        return "memory.correct", {"assertion_id": assertion_id, "new_value": body.value}
    name = "memory.confirm" if body.state == "verified" else "memory.retract"
    return name, {"assertion_id": assertion_id}


def _given(**kw: Any) -> dict[str, Any]:
    """只留给了的参数（缺省值由查询自己定）。"""
    return {k: v for k, v in kw.items() if v is not None}


def _relation_map_routes(api: APIRouter, bus: Callable[[], CommandBus]) -> None:
    """关系版图的三条只读接口（路径比 ``/memory/{assertion_id}`` 先登记）。"""

    @api.get("/memory/related")
    async def related(scope: ScopeDep, entity_id: Annotated[str | None, Query()] = None,
                      q: Annotated[str | None, Query()] = None,
                      hops: Annotated[int | None, Query()] = None,
                      limit: Annotated[int | None, Query()] = None) -> dict[str, Any]:
        """关联与这时的语义检索方式。"""
        if (entity_id is None) == (q is None):
            raise InvalidRequestError("entity_id 与 q 必须给且只给一个")
        result = await bus().query(scope, "memory.related", _given(
            entity_id=entity_id, q=q, hops=hops, limit=limit))
        return {"relations": result["relations"], "semantic": result["semantic"]}

    @api.get("/memory/contradictions")
    async def contradictions(scope: ScopeDep, subject: Annotated[str | None, Query()] = None,
                             state: Annotated[str | None, Query()] = None) -> dict[str, Any]:
        """说法对不上的地方。"""
        result = await bus().query(scope, "memory.contradictions",
                                   _given(subject=subject, state=state))
        return {"contradictions": result["contradictions"]}

    @api.get("/memory/semantic")
    async def semantic(scope: ScopeDep) -> dict[str, Any]:
        """语义检索为什么开着或没开。"""
        return dict(await bus().query(scope, "memory.semantic_status", {}))


def router(composer: Composer) -> APIRouter:
    """记忆的三条接口。"""
    api = APIRouter()

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    if v2_active(composer, "relation_map") and "memory.related" in composer.queries():
        _relation_map_routes(api, bus)

    def _reorganize() -> ReorganizeApi:
        """取信息重新整理服务；未接入时明确报 503。"""
        port = composer.ports().get(ReorganizeApi)
        if port is None:
            raise _ReorganizeUnavailable("信息重新整理服务未启用")
        return cast("ReorganizeApi", port)

    @api.post("/memory/reorganize/plan")
    async def reorganize_plan(body: ReorganizePlanBody, scope: ScopeDep) -> dict[str, Any]:
        """按主人可选的自定义提示词（及可选目标实体）生成整理预览方案。"""
        try:
            return await _reorganize().plan_view(
                scope, instruction=body.instruction, entity_id=body.entity_id)
        except ModelNotConfigured as exc:
            raise _ReorganizeUnavailable("模型未配置，无法生成智能整理方案") from exc

    @api.post("/memory/reorganize/apply")
    async def reorganize_apply(body: ReorganizeApplyBody, scope: ScopeDep) -> dict[str, Any]:
        """逐条执行主人勾选确认的整理动作（可撤回）。"""
        return await _reorganize().apply(scope, body.actions)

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
