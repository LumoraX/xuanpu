"""用量、上限与主人的模型密钥接口（L10）。

- ``GET /v2/usage?month=YYYY-MM``：一个月的用量（查询 ``usage.month``）；
- ``PUT /v2/usage/cap``：设、改或去掉月上限（命令 ``usage.set_cap``）；
- ``PUT /v2/models/key``：设置模型密钥（命令 ``models.set_key``）；
- ``GET /v2/models/provider``：当前模型配置摘要（查询 ``models.provider``）。

写都经命令总线，权限、闸门、留痕在它的 ``dispatch`` 里做；这里只做翻译。密钥不进任何响应与日志。
"""

from __future__ import annotations

import dataclasses
from decimal import Decimal  # noqa: TC003 -- pydantic 字段类型要运行时可见
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError

from server.api.v2.deps import require_scope
from server.kernel.commands import CommandBus
from server.kernel.errors import InvalidRequestError, PlatformError
from server.kernel.scope import Scope

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.commands import CommandResult

__all__ = ["router"]

ScopeDep = Annotated[Scope, Depends(require_scope)]

_UNPROCESSABLE = frozenset({"base_url_refused", "key_required", "invalid_config"})
"""``models.set_key`` 里算「这次提交的内容不行」的错误码，回 422。"""

_CONFLICT = frozenset({"call_denied", "unpriced_model"})
"""``models.set_key`` 里与现状冲突的错误码（闸门没放行、与按美元的上限冲突），回 409 带原错误码。"""


class _RefusedError(PlatformError):
    """命令被拒：带指定的状态码与错误码，由应用统一成响应体。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        """记录状态码、错误码与对主人说的一句话。"""
        super().__init__(message)
        self.status = status
        self.code = code


class CapBody(BaseModel):
    """``PUT /v2/usage/cap`` 的请求体；多余字段不收。"""

    model_config = ConfigDict(extra="forbid")

    amount: Decimal | None = None
    unit: Literal["usd", "tokens"] = "usd"
    near_ratio: Decimal | None = None


class TierModels(BaseModel):
    """三档模型名。"""

    model_config = ConfigDict(extra="forbid")

    fast: str | None = None
    balanced: str | None = None
    deep: str | None = None


class KeyBody(BaseModel):
    """``PUT /v2/models/key`` 的请求体；多余字段不收，密钥用 ``SecretStr``。"""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["openai", "openai_compatible"]
    api_key: SecretStr | None = None
    base_url: str | None = None
    models: TierModels | None = None


async def _parse[T: BaseModel](request: Request, model: type[T]) -> T:
    """读 JSON 请求体并按严格模型校验；不合法 400（不回显入参，免得带出密钥）。"""
    try:
        raw = await request.json()
        return model.model_validate(raw)
    except (ValueError, ValidationError) as exc:
        raise InvalidRequestError("请求体不合法") from exc


def _undo_json(result: CommandResult) -> dict[str, Any] | None:
    """撤回句柄的 JSON 形状；没有就是 ``None``。"""
    if result.undo is None:
        return None
    encoded: dict[str, Any] = jsonable_encoder(dataclasses.asdict(result.undo))
    return encoded


def _key_refusal(result: CommandResult) -> PlatformError:
    """把 ``models.set_key`` 的拒绝翻成对应的状态码与错误码。"""
    code = result.data.get("error") if isinstance(result.data, dict) else None
    reason = result.reason or "没办成"
    if code == "key_invalid":
        return _RefusedError(422, "key_invalid", "密钥无效")
    if code in _UNPROCESSABLE:
        return _RefusedError(422, cast("str", code), reason)
    if code == "provider_unavailable":
        return _RefusedError(503, "provider_unavailable", reason)
    if code in _CONFLICT:
        return _RefusedError(409, cast("str", code), reason)
    return _RefusedError(409, "command_refused", reason)


def _cap_refusal(result: CommandResult) -> PlatformError:
    """``usage.set_cap`` 的拒绝：金额或比例不合法 422 ``invalid_cap``，其余（如没价格）409。"""
    code = result.data.get("error") if isinstance(result.data, dict) else None
    reason = result.reason or "没办成"
    if code == "invalid_cap":
        return _RefusedError(422, "invalid_cap", reason)
    return _RefusedError(409, "cap_refused", reason)


def router(composer: Composer) -> APIRouter:
    """用量与模型密钥的四条接口。"""
    api = APIRouter()

    def bus() -> CommandBus:
        """组合根里的命令总线。"""
        return cast("CommandBus", composer.port(CommandBus))

    @api.get("/usage")
    async def get_usage(scope: ScopeDep, month: str | None = None) -> Any:
        """一个月的用量；月份不合法 400。"""
        params = {} if month is None else {"month": month}
        return await bus().query(scope, "usage.month", params)

    @api.put("/usage/cap")
    async def put_cap(request: Request, scope: ScopeDep) -> dict[str, Any]:
        """设、改或去掉月上限；不带 ``near_ratio`` 沿用原来的；不合法 422，冲突 409。"""
        body = await _parse(request, CapBody)
        if "amount" not in body.model_fields_set:
            # 漏写金额不能当成「去掉上限」：去掉要明确写 null
            raise InvalidRequestError("amount 必填；要去掉上限请明确给 null")
        payload = body.model_dump(exclude_none=True)
        payload["amount"] = body.amount
        result = await bus().dispatch(scope, "usage.set_cap", payload)
        if not result.ok:
            raise _cap_refusal(result)
        return {"cap": jsonable_encoder(result.data), "undo": _undo_json(result)}

    @api.put("/models/key")
    async def put_key(request: Request, scope: ScopeDep) -> dict[str, Any]:
        """设置模型密钥；响应只有 ``key_hint``，没有密钥。"""
        body = await _parse(request, KeyBody)
        tiers = body.models or TierModels()
        payload: dict[str, Any] = {
            "provider": body.provider, "api_key": body.api_key, "base_url": body.base_url,
            "fast_model": tiers.fast, "balanced_model": tiers.balanced, "deep_model": tiers.deep}
        result = await bus().dispatch(scope, "models.set_key", payload)
        if not result.ok:
            raise _key_refusal(result)
        return {**jsonable_encoder(result.data), "undo": _undo_json(result)}

    @api.get("/models/provider")
    async def get_provider(scope: ScopeDep) -> Any:
        """当前模型配置摘要。"""
        return await bus().query(scope, "models.provider", {})

    return api
