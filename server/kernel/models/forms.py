"""模型密钥、档位与月上限的领域命令与查询（规范第 4 节）：「更多」→ 设置里的手动兜底。

命令与管家共用同一条路（命令总线）；这里只写处理函数与入参模型，权限、闸门、留痕由总线做。
密钥只在 ``models.set_key`` 的入参里出现（``SecretStr``），验证通过后进保管库；撤回用的反向命令
只带令牌，响应、事件、留痕里都没有密钥。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, SecretStr

from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import InvalidRequestError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.models.gateway import ModelCallDenied, ProviderCallFailed
from server.kernel.models.ports import (
    ModelKeyRejected,
    ModelNotConfigured,
    ModelProviderUnavailable,
)
from server.kernel.models.providers import (
    BaseUrlRefused,
    ProviderConfig,
    has_unpriced_model,
    provider_config,
)
from server.kernel.models.usage import Cap

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.models.gateway import OwnerModelGateway
    from server.kernel.models.keys import ProviderSettings
    from server.kernel.models.providers import ProviderKind, ProviderPreset
    from server.kernel.models.usage import UsageLedger
    from server.kernel.scope import Scope


@dataclass(frozen=True)
class UsageServices:
    """本线命令用到的真实现，组合模块在第一次用到时造好。

    Attributes:
        settings: 主人的供应商配置与密钥。
        ledger: 用量账本（含月上限）。
        gateway: 模型网关（验证密钥用它）。
        undo: 撤回登记处。
        presets: 供应商预设（合成配置、判断有没有价格）。
    """

    settings: ProviderSettings
    ledger: UsageLedger
    gateway: OwnerModelGateway
    undo: UndoRegistry
    presets: Mapping[ProviderKind, ProviderPreset]


def _label(zh: str, en: str) -> Any:
    """字段文案：中英两种都给全。"""
    return {"label": {"zh": zh, "en": en}}


class SetKeyInput(BaseModel):
    """``models.set_key`` 的入参。"""

    provider: Literal["openai", "openai_compatible"] = Field(
        json_schema_extra=_label("服务商", "Provider"))
    api_key: SecretStr | None = Field(
        default=None,
        json_schema_extra=_label("密钥（本机模型可不填）", "API key (optional for local)"))
    base_url: str | None = Field(
        default=None,
        json_schema_extra=_label("接口地址（兼容接口必填）", "Base URL (required for compatible)"))
    fast_model: str | None = Field(default=None, json_schema_extra=_label("快档模型", "Fast model"))
    balanced_model: str | None = Field(
        default=None, json_schema_extra=_label("均衡档模型", "Balanced model"))
    deep_model: str | None = Field(default=None, json_schema_extra=_label("深档模型", "Deep model"))


class RestoreKeyInput(BaseModel):
    """``models.restore_key`` 的入参：只有撤回令牌，没有密钥。"""

    token: str = Field(json_schema_extra=_label("撤回令牌", "Undo token"))


class TierModelsInput(BaseModel):
    """``models.set_tier_models`` 的入参：给了哪档就改哪档。"""

    fast_model: str | None = Field(default=None, json_schema_extra=_label("快档模型", "Fast model"))
    balanced_model: str | None = Field(
        default=None, json_schema_extra=_label("均衡档模型", "Balanced model"))
    deep_model: str | None = Field(default=None, json_schema_extra=_label("深档模型", "Deep model"))


class RemoveKeyInput(BaseModel):
    """``models.remove_key`` 的入参：没有字段。"""


class SetCapInput(BaseModel):
    """``usage.set_cap`` 的入参；金额不填表示去掉上限，提醒比例不填沿用原来的（原来没有为 0.8）。"""

    amount: Decimal | None = Field(
        default=None,
        json_schema_extra=_label("月上限（不填为去掉）", "Monthly cap (empty to remove)"))
    unit: Literal["usd", "tokens"] = Field(
        default="usd", json_schema_extra=_label("单位", "Unit"))
    near_ratio: Decimal | None = Field(
        default=None,
        json_schema_extra=_label("提醒比例（不填沿用原来的）",
                                 "Warning ratio (empty keeps current)"))


class MonthParams(BaseModel):
    """``usage.month`` 的参数。"""

    month: str | None = None


class NoParams(BaseModel):
    """没有参数的查询。"""


def _models_of(inp: SetKeyInput | TierModelsInput) -> dict[str, str]:
    """入参里给了的档位模型，键是档位名。"""
    picked = {"fast": inp.fast_model, "balanced": inp.balanced_model, "deep": inp.deep_model}
    return {tier: name for tier, name in picked.items() if name is not None}


def _refuse(reason: str, **data: Any) -> CommandResult:
    """一次被拒的结果：一句话理由加机器可读的错误码。"""
    return CommandResult(ok=False, data=dict(data), reason=reason)


_UNPRICED_SWITCH = "先把上限改成按 token 设"
"""有按美元的上限时，不许换到没价格的模型（换过去之后花费记 0，上限就再也到不了）。"""


async def _blocks_unpriced(svc: UsageServices, scope: Scope, config: ProviderConfig) -> bool:
    """当前有按美元的月上限，而 ``config`` 里有没价格的模型。"""
    if not has_unpriced_model(config, svc.presets):
        return False
    cap = await svc.ledger.cap(scope)
    return cap is not None and cap.unit == "usd"


async def _info(services: UsageServices, scope: Scope) -> dict[str, Any]:
    """当前配置摘要（字典）；不含密钥，只含提示。"""
    return asdict(await services.gateway.provider(scope))


async def _verify(services: UsageServices, scope: Scope, config: ProviderConfig,
                  key: str) -> CommandResult | None:
    """验证密钥；通过返回 None，不通过返回要交回的拒绝结果（不存任何东西）。

    错误码：``key_required``、``base_url_refused``、``key_invalid``（服务商拒了密钥）、
    ``invalid_config``（服务商不接受这次请求，多半是模型名或接口地址填错）、
    ``call_denied``（闸门没放行验证调用）、``provider_unavailable``（限流、服务商内部或传输错误）。
    """
    if not key and not (config.kind == "openai_compatible" and config.is_loopback()):
        return _refuse("要填密钥", error="key_required")
    try:
        await services.gateway.verify(scope, config, key)
    except BaseUrlRefused as exc:
        return _refuse(f"接口地址不能用：{exc}", error="base_url_refused")
    except ModelKeyRejected:
        return _refuse("服务商不认这把密钥，请检查后重填", error="key_invalid")
    except ModelCallDenied as exc:
        return _refuse(f"闸门没有放行这次验证调用：{exc}", error="call_denied")
    except ProviderCallFailed as exc:
        if exc.failure_class == "invalid_request":
            return _refuse("服务商不接受这次请求，请检查模型名与接口地址",
                           error="invalid_config")
        return _refuse(f"现在连不上服务商：{exc}", error="provider_unavailable")
    except ModelProviderUnavailable as exc:
        return _refuse(f"现在连不上服务商：{exc}", error="provider_unavailable")
    return None


def _set_key(services: Callable[[], UsageServices]) -> Callable[..., Any]:
    """造 ``models.set_key`` 的处理函数。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """先验证（发一次很小的探测调用），通过才存，并登记撤回。"""
        inp: SetKeyInput = model
        svc = services()
        try:
            config = provider_config(inp.provider, base_url=inp.base_url,
                                     models=_models_of(inp), presets=svc.presets)
        except InvalidRequestError as exc:
            return _refuse(str(exc), error="invalid_config")
        if await _blocks_unpriced(svc, scope, config):
            return _refuse(_UNPRICED_SWITCH, error="unpriced_model")
        key = inp.api_key.get_secret_value() if inp.api_key is not None else ""
        refused = await _verify(svc, scope, config, key)
        if refused is not None:
            return refused
        token = await svc.settings.save(scope, config, key or None)
        undo = await svc.undo.register(scope, command="models.restore_key",
                                       inverse={"token": token},
                                       summary="恢复上一份模型密钥与配置")
        return CommandResult(ok=True, data=await _info(svc, scope), undo=undo)

    return handler


def _restore_key(services: Callable[[], UsageServices]) -> Callable[..., Any]:
    """造 ``models.restore_key`` 的处理函数：令牌对不上（被盖过或过期）就拒绝。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """按令牌撤回到上一份配置；有按美元的上限而那份配置没价格时拒绝。"""
        inp: RestoreKeyInput = model
        svc = services()
        valid, target = await svc.settings.restorable(scope, inp.token)
        if valid and target is not None and await _blocks_unpriced(svc, scope, target.config):
            return _refuse(_UNPRICED_SWITCH, error="unpriced_model")
        if not valid or not await svc.settings.restore(scope, inp.token):
            return _refuse("这次改动已被更新的配置盖过，或已超过撤回期限", error="stale_undo")
        return CommandResult(ok=True, data=await _info(svc, scope))

    return handler


def _set_tier_models(services: Callable[[], UsageServices]) -> Callable[..., Any]:
    """造 ``models.set_tier_models`` 的处理函数。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """改给了的档位，反向命令带旧值。"""
        inp: TierModelsInput = model
        svc = services()
        given = _models_of(inp)
        if not given:
            return _refuse("至少要改一档的模型", error="nothing_to_change")
        stored = await svc.settings.current(scope)
        if stored is not None:
            merged = ProviderConfig(kind=stored.kind, base_url=stored.base_url,
                                    models={**stored.models, **given})
            if await _blocks_unpriced(svc, scope, merged):
                return _refuse(_UNPRICED_SWITCH, error="unpriced_model")
        try:
            old = await svc.settings.set_models(scope, given)
        except ModelNotConfigured:
            return _refuse("还没配模型密钥，先去配", error="not_configured")
        except InvalidRequestError as exc:
            return _refuse(str(exc), error="invalid_config")
        inverse = {f"{tier}_model": old[tier] for tier in given}
        undo = await svc.undo.register(scope, command="models.set_tier_models",
                                       inverse=inverse, summary="恢复档位原来的模型")
        return CommandResult(ok=True, data=await _info(svc, scope), undo=undo)

    return handler


def _remove_key(services: Callable[[], UsageServices]) -> Callable[..., Any]:
    """造 ``models.remove_key`` 的处理函数。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """删干净密钥与配置；不留撤回（主人明说删就删干净）。"""
        removed = await services().settings.remove(scope)
        return CommandResult(ok=True, data={"removed": removed})

    return handler


def _cap_data(cap: Cap | None) -> dict[str, Any]:
    """上限的 JSON 形状；金额写成字符串，不丢精度。"""
    if cap is None:
        return {"amount": None, "unit": None, "near_ratio": None}
    return {"amount": str(cap.amount), "unit": cap.unit, "near_ratio": str(cap.near_ratio)}


async def _unpriced(svc: UsageServices, scope: Scope) -> bool:
    """当前配了供应商、且某档模型在预设里没有价格（本机模型不算，与网关记账一致）。"""
    stored = await svc.settings.current(scope)
    return stored is not None and has_unpriced_model(stored.config, svc.presets)


_DEFAULT_NEAR_RATIO = Decimal("0.8")
"""从没设过上限、也没给提醒比例时用的比例。"""


def _new_cap(inp: SetCapInput, current: Cap | None) -> Cap | None:
    """按入参造上限；金额为空表示去掉；提醒比例不填沿用 ``current`` 的（没有则 0.8）。

    不合法抛 ``InvalidRequestError``。
    """
    if inp.amount is None:
        return None
    ratio = inp.near_ratio
    if ratio is None:
        ratio = current.near_ratio if current is not None else _DEFAULT_NEAR_RATIO
    try:
        return Cap(amount=inp.amount, unit=inp.unit, near_ratio=ratio)
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc



def _set_cap(services: Callable[[], UsageServices]) -> Callable[..., Any]:
    """造 ``usage.set_cap`` 的处理函数。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """设、改或去掉月上限，反向命令带旧值（旧的没有则金额为空）。"""
        inp: SetCapInput = model
        svc = services()
        try:
            cap = _new_cap(inp, await svc.ledger.cap(scope))
        except InvalidRequestError as exc:
            return _refuse(str(exc), error="invalid_cap")
        if cap is not None and cap.unit == "usd" and await _unpriced(svc, scope):
            return _refuse("这个模型没有价格，上限只能按 token 设", error="unpriced_model")
        old = await svc.ledger.set_cap(scope, cap)
        inverse = _cap_data(old)
        undo = await svc.undo.register(scope, command="usage.set_cap",
                                       inverse={k: v for k, v in inverse.items() if v is not None},
                                       summary="恢复上一个月上限")
        return CommandResult(ok=True, data=_cap_data(cap), undo=undo)

    return handler


def _spec(name: str, model: type[BaseModel], handler: Callable[..., Any],
          title: dict[str, str], *, change: Literal["modify", "delete"] = "modify",
          undoable: bool = True) -> CommandSpec:
    """一条设置栏的命令：主人自己的地盘、碰设置。"""
    return CommandSpec(
        name=name, input_model=model, handler=handler,
        form=form_from_model(model, section="settings"), effect=EffectClass.OWNER_DOMAIN,
        title=title, change=change, touches=frozenset({"setting"}), undoable=undoable)


def commands(services: Callable[[], UsageServices]) -> list[CommandSpec]:
    """本线的五条命令；``services`` 在处理函数里才调用（第一次用到才造）。"""
    return [
        _spec("models.set_key", SetKeyInput, _set_key(services),
              {"zh": "设置模型密钥", "en": "Set model key"}),
        _spec("models.restore_key", RestoreKeyInput, _restore_key(services),
              {"zh": "恢复上一份模型密钥", "en": "Restore previous model key"}, undoable=False),
        _spec("models.set_tier_models", TierModelsInput, _set_tier_models(services),
              {"zh": "改档位模型", "en": "Set tier models"}),
        _spec("models.remove_key", RemoveKeyInput, _remove_key(services),
              {"zh": "删除模型密钥", "en": "Remove model key"}, change="delete", undoable=False),
        _spec("usage.set_cap", SetCapInput, _set_cap(services),
              {"zh": "设置月用量上限", "en": "Set monthly usage cap"}),
    ]


def queries(services: Callable[[], UsageServices]) -> list[QuerySpec]:
    """本线的两条查询：``usage.month`` 与 ``models.provider``。"""

    async def month(scope: Scope, params: Any) -> Any:
        """某月用量汇总。"""
        return await services().ledger.month(scope, params.month)

    async def provider(scope: Scope, params: Any) -> Any:
        """当前模型配置摘要（无密钥）。"""
        return await _info(services(), scope)

    return [QuerySpec("usage.month", MonthParams, month),
            QuerySpec("models.provider", NoParams, provider)]


__all__ = ["UsageServices", "commands", "queries"]
