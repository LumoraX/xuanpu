"""命令总线（规范第 6 节）：管家的工具与「更多」的表单走同一条路。

权限、闸门、留痕只在 ``dispatch`` 里做一次。顺序：找命令 → 校验入参 → 按第 6 节的规则拼
``GateRequest`` → 闸门不放行就返回 ``ok=False`` 与理由（处理函数不调）→ 放行才调处理函数，
做完用 ``Gate.record`` 记结果。

出错的分法：
- 程序员的错（命令没登记、主人本人却说来源不是主人、非主人没传 ``origin``）直接抛异常；
- 主人或管家给的入参不合法，返回 ``ok=False`` 与一句理由，不过闸、不调处理函数；理由里不回显入参。

查询只读主人自己的数据，不过闸；参数不合法抛 ``InvalidRequestError``。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable  # noqa: TC003 —— get_type_hints 运行时解析
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

import anyio
from pydantic import BaseModel, TypeAdapter, ValidationError

from server.kernel.errors import InvalidRequestError, NotFoundError, PlatformError
from server.kernel.forms import LOCALES, FormSpec, render_form, resolve_locale
from server.kernel.gate.ports import (
    Change,
    EffectClass,
    GateRequest,
    Origin,
    Protected,
    UndoHandle,  # noqa: TC001 —— get_type_hints 运行时解析
)
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import (
    EXTERNAL_LABEL,
    OWNER_LABEL,
    Scope,  # noqa: TC001 —— get_type_hints 运行时解析
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.forms import RenderedForm
    from server.kernel.gate.ports import Gate
    from server.kernel.scope import Label

__all__ = [
    "Change",
    "CommandBus",
    "CommandNotFound",
    "CommandResult",
    "CommandSpec",
    "FormMissing",
    "InMemoryCommandBus",
    "Protected",
    "QuerySpec",
]

_NEEDS_PURPOSE = frozenset({EffectClass.MODEL_CALL, EffectClass.SEARCH})
"""这两种效应要带用途，闸门据此问预算（R7）。"""

_CHANGES: tuple[str, ...] = get_args(Change)
_PROTECTED: frozenset[str] = frozenset(get_args(Protected))
_NAME = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
"""命令与查询名：``<上下文>.<动词>``，如 ``agenda.create_todo``。"""


class CommandNotFound(NotFoundError):
    """命令或查询没登记。"""

    code = "command_not_found"


class FormMissing(PlatformError):
    """命令没带表单：「更多」里必须能手动做完（红线 8），所以登记失败。"""

    code = "form_missing"


@dataclass(frozen=True)
class CommandResult:
    """一次命令的结果。

    Attributes:
        ok: 办成没有。
        data: 返回给调用方的数据。
        undo: 撤回句柄；主人自己地盘里的改动都要带。
        decision_id: 停在闸门前时带。
        reason: 被拒时给主人看的一句话。
    """

    ok: bool
    data: dict[str, Any]
    undo: UndoHandle | None = None
    decision_id: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class CommandSpec:
    """一条领域命令。

    Attributes:
        name: ``<上下文>.<动词>``。
        input_model: 入参模型。
        handler: 处理函数，收到的是校验过的入参模型实例。
        form: 「更多」里的手动兜底；没有就登记失败。
        effect: 效应类别，见第 7.1 节。
        title: ``{"zh": ..., "en": ...}``。
        change: 原样带进 ``GateRequest``。
        touches: 碰到的受保护对象，原样带进 ``GateRequest``。
        target: 固定的目标；只有 ``"self"``（发给主人自己）。与 ``target_field`` 二选一。
        target_field: 入参里哪个字段是目标（如收件人）；分发时取校验后的值转成字符串。
        purpose: 用途；``effect`` 是 ``MODEL_CALL``、``SEARCH`` 时必填。
    """

    name: str
    input_model: type[BaseModel]
    handler: Callable[[Scope, BaseModel], Awaitable[CommandResult]]
    form: FormSpec
    effect: EffectClass
    title: dict[str, str]
    change: Change = "modify"
    touches: frozenset[Protected] = field(default_factory=frozenset)
    target: Literal["self"] | None = None
    target_field: str | None = None
    purpose: UsagePurpose | None = None


@dataclass(frozen=True)
class QuerySpec:
    """一条只读查询（「更多」各栏的列表等）。

    Attributes:
        name: ``<上下文>.<名词>``。
        params_model: 参数模型。
        handler: 处理函数，收到的是校验过的参数模型实例。
    """

    name: str
    params_model: type[BaseModel]
    handler: Callable[[Scope, BaseModel], Awaitable[Any]]


class CommandBus(Protocol):
    """命令总线。"""

    def register(self, spec: CommandSpec) -> None:
        """登记一条命令；没表单抛 ``FormMissing``，别的不合法抛 ``ValueError``。"""
        ...

    def register_query(self, spec: QuerySpec) -> None:
        """登记一条查询。"""
        ...

    async def dispatch(self, scope: Scope, name: str, payload: Mapping[str, Any], *,
                       labels: Sequence[Label] | None = None,
                       origin: Origin | None = None,
                       idempotency_key: str | None = None) -> CommandResult:
        """执行一条命令：校验、过闸、调处理函数、留痕。"""
        ...

    async def query(self, scope: Scope, name: str, params: Mapping[str, Any]) -> Any:
        """执行一条查询。"""
        ...

    def forms(self, locale: str) -> list[RenderedForm]:
        """按语言渲染全部命令的表单。"""
        ...


def _check_name(kind: str, name: str) -> None:
    """名字要是 ``<上下文>.<动词>``。"""
    if not _NAME.match(name):
        raise ValueError(f"{kind}名 {name!r} 要写成 <上下文>.<动词>，小写加下划线")


def _check_spec(spec: CommandSpec) -> None:
    """登记前的校验：表单、效应、标题、变更类别、目标、用途、表单与入参模型对得上。"""
    _check_name("命令", spec.name)
    if spec.form is None:
        raise FormMissing(f"命令 {spec.name} 没有表单，「更多」里做不完")
    if not isinstance(spec.effect, EffectClass):
        raise ValueError(f"命令 {spec.name} 没声明 effect")
    missing = [loc for loc in LOCALES if not spec.title.get(loc)]
    if missing:
        raise ValueError(f"命令 {spec.name} 的 title 缺 {'、'.join(missing)}")
    if spec.change not in _CHANGES or not spec.touches <= _PROTECTED:
        raise ValueError(f"命令 {spec.name} 的 change 或 touches 不合法")
    _check_target_and_purpose(spec)
    _check_form_matches_model(spec)


def _check_target_and_purpose(spec: CommandSpec) -> None:
    """目标只能二选一、目标字段要在入参里；调模型与搜索要带用途。"""
    if spec.target not in (None, "self"):
        raise ValueError(f"命令 {spec.name} 的 target 只能是 'self'")
    if spec.target is not None and spec.target_field is not None:
        raise ValueError(f"命令 {spec.name} 的 target 与 target_field 只能给一个")
    if spec.target_field is not None and spec.target_field not in spec.input_model.model_fields:
        raise ValueError(f"命令 {spec.name} 的 target_field {spec.target_field!r} 不在入参里")
    if spec.purpose is not None and not isinstance(spec.purpose, UsagePurpose):
        raise ValueError(f"命令 {spec.name} 的 purpose 不是 UsagePurpose")
    if spec.effect in _NEEDS_PURPOSE and spec.purpose is None:
        raise ValueError(f"命令 {spec.name} 的 effect 是 {spec.effect}，必须带 purpose")


def _check_form_matches_model(spec: CommandSpec) -> None:
    """表单字段都在入参里、必填字段都在表单里、可选值都能被入参模型收下。"""
    model_fields = spec.input_model.model_fields
    form_names = {f.name for f in spec.form.fields}
    stray = form_names - set(model_fields)
    uncovered = {n for n, info in model_fields.items() if info.is_required()} - form_names
    if stray or uncovered:
        raise ValueError(f"命令 {spec.name} 的表单与入参对不上：多出 {sorted(stray)}，"
                         f"缺必填 {sorted(uncovered)}")
    for form_field in spec.form.fields:
        if form_field.kind in ("select", "multiselect"):
            adapter: TypeAdapter[Any] = TypeAdapter(model_fields[form_field.name].annotation)
            _check_options(spec.name, form_field.name, form_field.kind, form_field.options, adapter)


def _check_options(command: str, name: str, kind: str, options: tuple[str, ...],
                   adapter: TypeAdapter[Any]) -> None:
    """表单只会交回字符串：每个可选值原样提交都得被字段类型收下，不然表单交不上去。"""
    for option in options:
        value: Any = [option] if kind == "multiselect" else option
        try:
            adapter.validate_python(value)
        except ValidationError as exc:
            raise ValueError(f"命令 {command} 的字段 {name} 的可选值 {option!r} "
                             "提交回来过不了入参校验") from exc


def _describe(exc: ValidationError) -> str:
    """把校验错误说成一句话；只说哪个字段错在哪，不回显入参。"""
    parts = [f"{'.'.join(str(p) for p in err['loc']) or '入参'}：{err['msg']}"
             for err in exc.errors(include_input=False, include_url=False)]
    return "入参不合法：" + "；".join(parts)


def _provenance(scope: Scope, labels: Sequence[Label] | None,
                origin: Origin | None) -> tuple[Origin, tuple[Label, ...]]:
    """按第 6 节定来源与标签。

    主人本人：来源恒为 ``OWNER_SAID``（传了别的视为调用方写错），标签缺省 ``(OWNER_LABEL,)``。
    别的执行者：来源必须如实传；没传标签或传了空的，都按含外部内容算（宁可多拒）。
    """
    actor = scope.actor
    if actor.kind == "owner" and actor.id == scope.owner_id:
        if origin not in (None, Origin.OWNER_SAID):
            raise ValueError(f"主人本人调用时 origin 恒为 owner_said，不能是 {origin}")
        return Origin.OWNER_SAID, (OWNER_LABEL,) if labels is None else tuple(labels)
    if origin is None:
        raise ValueError(f"执行者 {actor.kind}:{actor.id} 不是主人本人，origin 必须如实传")
    return origin, tuple(labels) if labels else (EXTERNAL_LABEL,)


def _target_of(spec: CommandSpec, model: BaseModel) -> str | None:
    """目标：声明的常量，或入参里目标字段校验后的值（转成字符串）；都没声明就是 None。"""
    if spec.target_field is None:
        return spec.target
    value = getattr(model, spec.target_field)
    return None if value is None else str(value)


class InMemoryCommandBus:
    """进程内的命令总线。

    ``summary_locale`` 决定交给闸门的那句摘要用哪种语言的命令标题（摘要不含外部原文）。
    """

    def __init__(self, gate: Gate, *, summary_locale: str = "zh") -> None:
        """注入闸门与摘要语言。"""
        self._gate = gate
        self._summary_locale = resolve_locale(summary_locale)
        self._commands: dict[str, CommandSpec] = {}
        self._queries: dict[str, QuerySpec] = {}

    def register(self, spec: CommandSpec) -> None:
        """登记一条命令；没表单抛 ``FormMissing``，别的不合法或重名抛 ``ValueError``。"""
        _check_spec(spec)
        if spec.name in self._commands:
            raise ValueError(f"命令 {spec.name} 已经登记过")
        self._commands[spec.name] = spec

    def register_query(self, spec: QuerySpec) -> None:
        """登记一条查询；名字不合法或重名抛 ``ValueError``。"""
        _check_name("查询", spec.name)
        if spec.name in self._queries:
            raise ValueError(f"查询 {spec.name} 已经登记过")
        self._queries[spec.name] = spec

    async def dispatch(self, scope: Scope, name: str, payload: Mapping[str, Any], *,
                       labels: Sequence[Label] | None = None,
                       origin: Origin | None = None,
                       idempotency_key: str | None = None) -> CommandResult:
        """执行一条命令：找命令 → 校验入参 → 拼请求 → 过闸 → 放行才调处理函数。"""
        spec = self._commands.get(name)
        if spec is None:
            raise CommandNotFound(f"命令 {name} 没登记")
        # 来源是调用方的事，先查：入参再坏，非主人没传 origin 也要报出来
        resolved_origin, resolved_labels = _provenance(scope, labels, origin)
        try:
            model = spec.input_model.model_validate(dict(payload))
        except ValidationError as exc:
            return CommandResult(ok=False, data={}, reason=_describe(exc))
        request = GateRequest(
            scope=scope,
            effect=spec.effect,
            action=spec.name,
            target=_target_of(spec, model),
            input_labels=resolved_labels,
            origin=resolved_origin,
            summary=spec.title[self._summary_locale],
            change=spec.change,
            touches=spec.touches,
            purpose=spec.purpose,
            idempotency_key=idempotency_key,
        )
        decision = await self._gate.decide(request)
        if decision.verdict != "allow":
            # deny 与 confirm 都不动手：带上判定号与理由，等主人看
            return CommandResult(ok=False, data={}, decision_id=decision.decision_id,
                                 reason=decision.reason)
        return await self._run(spec, scope, model, decision.decision_id)

    async def _run(self, spec: CommandSpec, scope: Scope, model: BaseModel,
                   decision_id: str) -> CommandResult:
        """调处理函数并留痕：成败记 done/failed，被取消时结果不明记 unknown。"""
        try:
            result = await spec.handler(scope, model)
        except Exception:
            await self._gate.record(scope, decision_id, outcome="failed", receipt_ref=None)
            raise
        except BaseException:
            # 被取消：动作做到哪一步不清楚，屏蔽取消把「不明」记下来再往上抛
            with anyio.CancelScope(shield=True):
                await self._gate.record(scope, decision_id, outcome="unknown", receipt_ref=None)
            raise
        outcome: Literal["done", "failed"] = "done" if result.ok else "failed"
        await self._gate.record(scope, decision_id, outcome=outcome, receipt_ref=None)
        return result

    async def query(self, scope: Scope, name: str, params: Mapping[str, Any]) -> Any:
        """执行一条查询：只读主人自己的数据，不过闸。参数不合法抛 ``InvalidRequestError``。"""
        spec = self._queries.get(name)
        if spec is None:
            raise CommandNotFound(f"查询 {name} 没登记")
        try:
            model = spec.params_model.model_validate(dict(params))
        except ValidationError as exc:
            raise InvalidRequestError(_describe(exc)) from exc
        return await spec.handler(scope, model)

    def forms(self, locale: str) -> list[RenderedForm]:
        """按语言渲染全部命令的表单，按命令名排序；不认识的语言抛 ``ValueError``。"""
        resolved = resolve_locale(locale)
        return [render_form(spec.name, spec.title, spec.form, resolved)
                for _, spec in sorted(self._commands.items())]
