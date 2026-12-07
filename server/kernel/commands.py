"""命令总线（规范第 6 节）：管家的工具与「更多」的表单走同一条路。

权限、闸门、留痕只在 ``dispatch`` 里做一次。顺序：找命令 → 校验入参 → 按第 6 节的规则拼
``GateRequest`` → 闸门不放行就返回 ``ok=False`` 与理由（处理函数不调）→ 放行才调处理函数，
做完用 ``Gate.record`` 记结果。

处理函数收三个参数：作用域、校验过的入参、``CommandContext``（这次调用的标签、来源、闸门判定号与
幂等键）。新记录要按标签打 ``trust``（R3：含外部内容的新建标 ``external``、待核实），所以处理函数
必须看得到来源。

留痕的结果：

- 处理函数正常返回 ``CommandResult``：``ok`` 记 ``done``，否则记 ``failed``；
- 处理函数抛异常记 ``failed``；但对外、钱、审批、承诺这四类动作可能已经发出去了，记 ``unknown``；
- 被取消、或返回的不是 ``CommandResult``：做到哪一步不清楚，记 ``unknown``（后者再抛 ``TypeError``）；
- 主人自己地盘里的新建、修改、删除成功了却没交回撤回句柄（``CommandSpec.undoable`` 为真时）：
  记 ``failed`` 并抛 ``UndoMissing``——产品目标要求这类改动都能撤回，漏了是程序员的错。

出错的分法：
- 程序员的错（命令没登记、主人本人却说来源不是主人、非主人没传 ``origin``、处理函数交回的东西不对）
  直接抛异常；
- 主人或管家给的入参不合法，返回 ``ok=False`` 与一句理由，不过闸、不调处理函数；理由里不回显入参。

查询只读主人自己的数据，不过闸；参数不合法抛 ``InvalidRequestError``。

第二版（``InMemoryCommandBus(v2=True)``，W3-0 契约稿第 4.1 节）：校验入参后调命令的 ``facts`` 钩子
取 ``GateFacts``，把它的 ``carried_labels`` 并进本次标签；OC 命令按第 3.4 节降级「主人说的」、过闸前
先写一份暂存（``server.kernel.commands_deferred``），核过的请求在拼齐后最后一步盖 ``owner_seal``；
放行与拒绝删掉暂存，``confirm`` 把判定号挂上暂存、交回 ``waiting=True``。纯规则在
``server.kernel.commands_v2``。第二版关着时与第一版逐字相同。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable  # noqa: TC003 —— get_type_hints 运行时解析
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

import anyio
from pydantic import BaseModel, TypeAdapter, ValidationError

from server.kernel import commands_v2, commands_v3
from server.kernel.commands_deferred import DeferralBusy
from server.kernel.errors import InvalidRequestError, NotFoundError, PlatformError
from server.kernel.forms import LOCALES, FormSpec, render_form, resolve_locale
from server.kernel.gate.policy import OC_EFFECTS
from server.kernel.gate.ports import (
    Basis,
    Change,
    EffectClass,
    GateFacts,  # noqa: TC001 —— get_type_hints 运行时解析
    GateRequest,
    Origin,
    Protected,
    SilenceIntent,
    UndoHandle,  # noqa: TC001 —— get_type_hints 运行时解析
)
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import (
    EXTERNAL_LABEL,
    Label,  # noqa: TC001 —— get_type_hints 运行时解析
    Scope,  # noqa: TC001 —— get_type_hints 运行时解析
)
from server.kernel.storage.ports import BlobRef, NotFound

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from server.kernel.clock import WallClock
    from server.kernel.commands_deferred import DeferredCommand, DeferredStore
    from server.kernel.forms import RenderedForm
    from server.kernel.gate.ports import Gate, GateDecision, OwnerWords
    from server.kernel.gate.seal import SealKey
    from server.kernel.storage.ports import BlobStore

logger = logging.getLogger(__name__)

__all__ = [
    "BUSY_REASON",
    "Change",
    "CommandBus",
    "CommandContext",
    "CommandNotFound",
    "CommandResult",
    "CommandSpec",
    "FactsHook",
    "FormMissing",
    "InMemoryCommandBus",
    "Protected",
    "QuerySpec",
    "UndoMissing",
]

_NEEDS_PURPOSE = frozenset({EffectClass.MODEL_CALL, EffectClass.SEARCH})
"""这两种效应要带用途，闸门据此问预算（R7）。"""

_READ_ONLY = frozenset({EffectClass.READ_EXTERNAL, EffectClass.MODEL_CALL, EffectClass.SEARCH})
"""只读不改的效应：``change`` 只能是 ``none``（不然 R1 会把它们当成改动去拒）。"""

_MAYBE_SENT = frozenset({EffectClass.OUTWARD, EffectClass.MONEY, EffectClass.APPROVAL,
                         EffectClass.COMMITMENT})
"""处理函数抛错时可能已经发出去的效应：结果记 ``unknown``，不记 ``failed``。"""

_UNDOABLE_CHANGES = frozenset({"create", "modify", "delete"})
"""主人自己地盘里这几类改动成功后必须交回撤回句柄。"""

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


class UndoMissing(RuntimeError):  # noqa: N818 —— 与 FormMissing 同一套命名
    """主人自己地盘里的改动成功了却没交回撤回句柄：处理函数写漏了，是程序员的错。"""


@dataclass(frozen=True)
class CommandContext:
    """一次命令调用的来历，交给处理函数（第三个参数）。

    Attributes:
        labels: 这次用到的数据的标签（与交给闸门的 ``input_labels`` 相同）；新记录据此打 ``trust``。
        origin: 来源（与交给闸门的相同）。
        decision_id: 闸门的判定号；处理函数要回执、要对上留痕时用它。
        idempotency_key: 调用方给的幂等键；没给为 None。
        basis: 这次办的依据（第二版）：放行时是判定上的 ``basis``，门后执行时是触发事件带来的。
        grant_id: 用到的长期授权号（第二版）。
        deferred: 是不是门后执行（拍板或久不回之后才办）。
    """

    labels: tuple[Label, ...]
    origin: Origin
    decision_id: str
    idempotency_key: str | None
    basis: Basis | None = None
    grant_id: str | None = None
    deferred: bool = False


@dataclass(frozen=True)
class CommandResult:
    """一次命令的结果。

    Attributes:
        ok: 办成没有。
        data: 返回给调用方的数据。
        undo: 撤回句柄；主人自己地盘里的改动都要带。
        decision_id: 停在闸门前时带。
        reason: 被拒时给主人看的一句话。
        waiting: 停在门前等主人定（第二版 ``confirm``）；与 ``decision_id`` 一起出现。
        receipt_ref: 对外动作的回执；总线原样交给 ``Gate.record``。
    """

    ok: bool
    data: dict[str, Any]
    undo: UndoHandle | None = None
    decision_id: str | None = None
    reason: str | None = None
    waiting: bool = False
    receipt_ref: str | None = None


FactsHook = Callable[[Scope, BaseModel], Awaitable[GateFacts]]
"""命令声明的事实钩子：从校验过的入参算 ``GateFacts``；只读、不改任何东西。入参说不清（如缺拟稿）
抛 ``InvalidRequestError``，总线化成 ``ok=False`` 与它的话，不过闸。"""


@dataclass(frozen=True)
class CommandSpec:
    """一条领域命令。

    Attributes:
        name: ``<上下文>.<动词>``。
        input_model: 入参模型。
        handler: 处理函数 ``handler(scope, input, ctx)``：作用域、校验过的入参模型实例、
            ``CommandContext``。
        form: 「更多」里的手动兜底；没有就登记失败。
        effect: 效应类别，见第 7.1 节。
        title: ``{"zh": ..., "en": ...}``。
        change: 原样带进 ``GateRequest``。
        touches: 碰到的受保护对象，原样带进 ``GateRequest``。
        target: 固定的目标；只有 ``"self"``（发给主人自己）。与 ``target_field`` 二选一。
        target_field: 入参里哪个字段是目标（如收件人）；分发时取校验后的值转成字符串。
        purpose: 用途；``effect`` 是 ``MODEL_CALL``、``SEARCH`` 时必填。
        undoable: 为真（缺省）时，``OWNER_DOMAIN`` 的新建、修改、删除成功后必须交回撤回句柄；
            有意不可撤回的命令（如「忘掉」一条记忆、撤回用的反向命令）写 ``False``。
        facts: 事实钩子（第二版的 OC 命令必填，由 ``tests/server/test_v2_wiring.py`` 检查）。
    """

    name: str
    input_model: type[BaseModel]
    handler: Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]]
    form: FormSpec
    effect: EffectClass
    title: dict[str, str]
    change: Change = "modify"
    touches: frozenset[Protected] = field(default_factory=frozenset)
    target: Literal["self"] | None = None
    target_field: str | None = None
    purpose: UsagePurpose | None = None
    undoable: bool = True
    facts: FactsHook | None = None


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
                       idempotency_key: str | None = None,
                       evidence_ref: str | None = None,
                       on_silence: SilenceIntent | None = None,
                       upload_keys: tuple[str, ...] = ()) -> CommandResult:
        """执行一条命令：校验、过闸、调处理函数、留痕。

        ``evidence_ref``（主人那条消息的 id）与 ``on_silence``（久不回时打算怎么办）只有第二版看。
        ``upload_keys`` 是「更多」这次请求真正存下的上传（只有 HTTP 入口给；管家与对话路径一律空），
        停在门前时随暂存走、作废时删掉；不从入参推算（入参可以引用主人旧的上传）。
        """
        ...

    async def resume(self, scope: Scope, deferral_id: str, *,
                     decision_id: str | None = None,
                     basis: Basis | None = None) -> CommandResult:
        """门后执行一份暂存（只给门后执行的处理器用）：不过闸、不重新判定。

        ``decision_id``、``basis`` 由触发事件带来（``DecisionMade(approved)`` → ``owner_said``，
        ``SilenceSettled(act)`` → ``silence_rule``）。
        """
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
    if spec.effect in _READ_ONLY and spec.change != "none":
        raise ValueError(f"命令 {spec.name} 的 effect 是 {spec.effect}，只读不改，"
                         f"change 必须写 'none'（现在是 {spec.change!r}）")
    if not isinstance(spec.undoable, bool):
        raise ValueError(f"命令 {spec.name} 的 undoable 要是布尔值")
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
                origin: Origin | None, *, v3: bool = False) -> tuple[Origin, tuple[Label, ...]]:
    """按第 6 节定来源与标签。

    主人本人（第三版含组织管理员）：来源恒为 ``OWNER_SAID``（传了别的视为调用方写错），标签缺省为当前隔间的主人标签。
    别的执行者：来源必须如实传；没传标签或传了空的，都按含外部内容算（宁可多拒）。
    """
    actor = scope.actor
    if commands_v3.is_owner_actor(scope, allow_org_admin=v3):
        if origin not in (None, Origin.OWNER_SAID):
            raise ValueError(f"主人本人调用时 origin 恒为 owner_said，不能是 {origin}")
        default = (commands_v3.default_owner_label(scope, v3=v3),)
        return Origin.OWNER_SAID, default if labels is None else tuple(labels)
    if origin is None:
        raise ValueError(f"执行者 {actor.kind}:{actor.id} 不是主人本人，origin 必须如实传")
    return origin, tuple(labels) if labels else (EXTERNAL_LABEL,)


def _needs_undo(spec: CommandSpec) -> bool:
    """这条命令成功后是否必须交回撤回句柄：主人地盘里的新建、修改、删除，且没声明不可撤回。"""
    return (spec.undoable and spec.effect is EffectClass.OWNER_DOMAIN
            and spec.change in _UNDOABLE_CHANGES)


def _target_of(spec: CommandSpec, model: BaseModel) -> str | None:
    """目标：声明的常量，或入参里目标字段校验后的值（转成字符串）；都没声明就是 None。"""
    if spec.target_field is None:
        return spec.target
    value = getattr(model, spec.target_field)
    return None if value is None else str(value)


def _revalidate(spec: CommandSpec, payload: Mapping[str, Any] | None) -> BaseModel | None:
    """门后执行前用命令当前的入参模型再校验暂存的入参；不过（或入参已清空）交回 ``None``。"""
    if payload is None:
        return None
    try:
        return spec.input_model.model_validate(dict(payload))
    except ValidationError:
        return None


BUSY_REASON = "同一件事正在处理，稍后再看"
"""同一幂等键的同一件事还在过闸或在执行时，第二个请求交回的理由。"""


class InMemoryCommandBus:
    """进程内的命令总线。

    ``summary_locale`` 决定交给闸门的那句摘要用哪种语言的命令标题（摘要不含外部原文）。
    ``v2=True`` 开第二版派发（W3-0 契约稿第 4.1 节），这时 ``deferred``、``clock``、``seal_key``
    必须给；``owner_words`` 不给时管家声称的「主人说的」一律降级。
    """

    def __init__(self, gate: Gate, *, summary_locale: str = "zh",
                 deferred: DeferredStore | None = None, owner_words: OwnerWords | None = None,
                 clock: WallClock | None = None, seal_key: SealKey | None = None,
                 v2: bool = False, v3: bool = False,
                 blobs: Callable[[], BlobStore] | None = None) -> None:
        """注入闸门与摘要语言；第二、三版另注入暂存、「主人说的」核对、时钟与盖戳钥匙。

        ``blobs`` 是上传所在的对象存储（取用时再解析）：同一幂等键还在等、这次请求又存了上传时，
        总线删掉这些新存的（不留孤儿）；没注入而遇到这种情形抛 ``RuntimeError``。

        Raises:
            ValueError: ``v3=True`` 却 ``v2=False``；或 ``v2=True`` 却缺暂存、时钟或钥匙。
        """
        if v3 and not v2:
            raise ValueError("第三版命令总线要求先开启第二版（v2=True）")
        if v2 and (deferred is None or clock is None or seal_key is None):
            raise ValueError("第二版命令总线要注入暂存 deferred、时钟 clock 与盖戳钥匙 seal_key")
        self._gate = gate
        self._summary_locale = resolve_locale(summary_locale)
        self._commands: dict[str, CommandSpec] = {}
        self._queries: dict[str, QuerySpec] = {}
        self._v2 = v2
        self._v3 = v3
        self._deferred = deferred
        self._owner_words = owner_words
        self._clock = clock
        self._seal_key = seal_key
        self._blobs = blobs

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
                       idempotency_key: str | None = None,
                       evidence_ref: str | None = None,
                       on_silence: SilenceIntent | None = None,
                       upload_keys: tuple[str, ...] = ()) -> CommandResult:
        """执行一条命令：找命令 → 来源与标签 → 校验入参 → 拼请求 → 过闸 → 放行才调处理函数。

        第一版不看 ``evidence_ref``、``on_silence``、``upload_keys``（交给闸门的请求与合并前逐字
        相同）。

        Raises:
            ValueError: ``upload_keys`` 里有不在 ``uploads/`` 下或含 ``..`` 段的键。
        """
        commands_v2.check_upload_keys(upload_keys)
        spec = self._commands.get(name)
        if spec is None:
            raise CommandNotFound(f"命令 {name} 没登记")
        # 来源是调用方的事，先查：入参再坏，非主人没传 origin 也要报出来
        resolved_origin, resolved_labels = _provenance(scope, labels, origin, v3=self._v3)
        try:
            model = spec.input_model.model_validate(dict(payload))
        except ValidationError as exc:
            return CommandResult(ok=False, data={}, reason=_describe(exc))
        if self._v2:
            return await self._dispatch_v2(spec, scope, model, resolved_origin, resolved_labels,
                                           idempotency_key, evidence_ref, on_silence,
                                           upload_keys)
        return await self._dispatch_v1(spec, scope, model, resolved_origin, resolved_labels,
                                       idempotency_key)

    def _request(self, spec: CommandSpec, scope: Scope, model: BaseModel, origin: Origin,
                 labels: tuple[Label, ...], idempotency_key: str | None) -> GateRequest:
        """按第 6 节的规则拼第一版的 ``GateRequest``（第二版在它上面再加字段）。"""
        return GateRequest(
            scope=scope,
            effect=spec.effect,
            action=spec.name,
            target=_target_of(spec, model),
            input_labels=labels,
            origin=origin,
            summary=spec.title[self._summary_locale],
            change=spec.change,
            touches=spec.touches,
            purpose=spec.purpose,
            idempotency_key=idempotency_key,
        )

    async def _dispatch_v1(self, spec: CommandSpec, scope: Scope, model: BaseModel,
                           origin: Origin, labels: tuple[Label, ...],
                           idempotency_key: str | None) -> CommandResult:
        """第一版：过闸 → 放行才调处理函数。"""
        request = self._request(spec, scope, model, origin, labels, idempotency_key)
        decision = await self._gate.decide(request)
        if decision.verdict != "allow":
            # deny 与 confirm 都不动手：带上判定号与理由，等主人看
            return CommandResult(ok=False, data={}, decision_id=decision.decision_id,
                                 reason=decision.reason)
        context = CommandContext(labels=labels, origin=origin,
                                 decision_id=decision.decision_id,
                                 idempotency_key=idempotency_key)
        return await self._run(spec, scope, model, context)

    async def _dispatch_v2(self, spec: CommandSpec, scope: Scope, model: BaseModel,
                           origin: Origin, labels: tuple[Label, ...],
                           idempotency_key: str | None, evidence_ref: str | None,
                           on_silence: SilenceIntent | None,
                           upload_keys: tuple[str, ...]) -> CommandResult:
        """第二版：事实 → 并标签 → 降级 → （OC）幂等键在等就交回、写暂存、盖戳 → 过闸 → 收尾。"""
        facts: GateFacts | None = None
        if spec.facts is not None:
            try:
                facts = await spec.facts(scope, model)
            except InvalidRequestError as exc:
                return CommandResult(ok=False, data={}, reason=str(exc))
        merged = commands_v2.merge_labels(labels, facts.carried_labels if facts else ())
        is_oc = spec.effect in OC_EFFECTS
        new_origin, claimed = await commands_v2.demote(
            scope, origin, is_oc=is_oc, evidence_ref=evidence_ref, facts=facts,
            owner_words=self._owner_words, now=self._now(), allow_org_admin=self._v3)
        request = replace(self._request(spec, scope, model, new_origin, merged, idempotency_key),
                          facts=facts, evidence_ref=evidence_ref, on_silence=on_silence,
                          claimed_origin=claimed)
        deferral: DeferredCommand | None = None
        if commands_v3.needs_deferral(request, is_oc=is_oc, v3=self._v3):
            if idempotency_key is not None:
                same = await self._same_key(spec, scope, idempotency_key, upload_keys)
                if same is not None:
                    return same
            try:
                deferral = await self._store().put_provisional(
                    scope, command=spec.name, payload=model.model_dump(mode="json"),
                    labels=merged, origin=new_origin, idempotency_key=idempotency_key,
                    evidence_ref=evidence_ref, upload_keys=upload_keys)
            except DeferralBusy as busy:
                # 同一件事的并发请求抢先占了位（查「在等的」时还没有它）：按它现在的状态交回
                return await self._busy(scope, busy.existing, upload_keys)
            request = replace(request, deferral_ref=deferral.id)
            if is_oc and commands_v2.vouched(request):
                # 核过的「主人说的」：请求拼齐之后最后一步盖戳（开工前评审 R3）
                request = replace(request, owner_seal=self._key().seal(request))
        decision = await self._gate.decide(request)
        return await self._after_gate(spec, scope, model, request, decision, deferral)

    async def _same_key(self, spec: CommandSpec, scope: Scope, idempotency_key: str,
                        upload_keys: tuple[str, ...]) -> CommandResult | None:
        """同一幂等键已有一件在等主人定：是同一件事就交回原判定，不是就按冲突拒；没有交回 ``None``。

        同一件事 = 同一命令、同一隔间、同一执行者（不交回别人的判定号）。交回原判定时，这次请求新存
        的上传删掉：暂存记着的是第一次的，这些没人引用。
        """
        pending = await self._store().waiting_for_key(scope, idempotency_key)
        if pending is None:
            return None
        if (pending.command, pending.compartment, pending.actor) != (
                spec.name, scope.compartment, scope.actor):
            return CommandResult(ok=False, data={},
                                 reason="幂等键已被另一件在等主人定的事占用，换一个幂等键再试")
        return await self._busy(scope, pending, upload_keys)

    async def _busy(self, scope: Scope, held: DeferredCommand,
                    upload_keys: tuple[str, ...]) -> CommandResult:
        """同一件事已有一份没终了的暂存。

        在等主人定：交回原判定（``waiting=True``），不再进一次「等我」；这次新存的上传由总线删掉
        （暂存记着的是第一次的，这些没人引用；调用方见 ``waiting`` 不会删）。还在过闸
        （``provisional``）或在执行（``running``）：不过闸、交回「同一件事正在处理，稍后再看」，
        ``waiting`` 为假——与别的「没办成」一样由调用方删这次的上传，总线不删（每批恰好删一次）。
        """
        if held.state != "waiting":
            return CommandResult(ok=False, data={}, reason=BUSY_REASON)
        if upload_keys:
            await self._discard_uploads(scope, upload_keys)
        return CommandResult(ok=False, data={}, decision_id=held.decision_id,
                             reason=held.decision_reason, waiting=True)

    async def _discard_uploads(self, scope: Scope, keys: tuple[str, ...]) -> None:
        """删掉这次请求新存、却没被任何暂存引用的上传；已经不在的记 WARNING 后继续。"""
        if self._blobs is None:
            raise RuntimeError("第二版命令总线没注入对象存储 blobs，删不了这次请求新存的上传")
        blobs = self._blobs()
        for key in keys:
            try:
                await blobs.delete(scope, BlobRef(key, 0, ""))
            except NotFound:
                logger.warning("这次请求新存的上传 %s 已不在", key)

    async def _after_gate(self, spec: CommandSpec, scope: Scope, model: BaseModel,
                          request: GateRequest, decision: GateDecision,
                          deferral: DeferredCommand | None) -> CommandResult:
        """第二版过闸之后：confirm 挂上暂存交回在等；其余删掉暂存，放行才调处理函数。"""
        if decision.verdict == "confirm" and deferral is not None:
            try:
                await self._store().attach(scope, deferral.id, decision.decision_id,
                                           reason=decision.reason)
            except Exception:
                # 判定在等、暂存却没挂上：一小时后会被当孤儿清掉，主人批准时执行不了；说清两个号
                logger.error("判定 %s 在等主人定，暂存 %s 却没挂上判定", decision.decision_id,
                             deferral.id)
                raise
            data: dict[str, Any] = {}
            if request.facts is not None and request.facts.draft_ref is not None:
                data["draft_ref"] = request.facts.draft_ref
            if decision.wait_until is not None:
                data["wait_until"] = decision.wait_until.isoformat()
            return CommandResult(ok=False, data=data, decision_id=decision.decision_id,
                                 reason=decision.reason, waiting=True)
        if deferral is not None:
            await self._store().drop(scope, deferral.id)
        if decision.verdict != "allow":
            return CommandResult(ok=False, data={}, decision_id=decision.decision_id,
                                 reason=decision.reason)
        context = CommandContext(labels=request.input_labels, origin=request.origin,
                                 decision_id=decision.decision_id,
                                 idempotency_key=request.idempotency_key,
                                 basis=decision.basis, grant_id=decision.grant_id)
        return await self._run(spec, scope, model, context)

    async def resume(self, scope: Scope, deferral_id: str, *,
                     decision_id: str | None = None,
                     basis: Basis | None = None) -> CommandResult:
        """门后执行（契约稿第 4.3 节）：领走 → 换回原执行者 → 再校验入参 → 调处理函数、留痕 → 记终态。

        领不到（已执行、已作废、已终了、不存在）交回 ``ok=False``、``reason="already_handled"``，
        什么都不做——同一判定的重复事件只执行一次。入参按命令当前的模型再校验不过（升级改了模型）
        或命令已不在：暂存与判定都记 ``failed``，交回 ``ok=False`` 与原因短码。处理函数抛错（或被
        取消）时暂存记 ``unknown`` 再往外抛（判定上的 ``unknown`` 由 ``_run`` 记），从不自动重发。

        Raises:
            RuntimeError: 第一版总线（没有暂存）。
            ConflictError: ``decision_id`` 与暂存上已挂的不同。
            ValueError: 暂存没有判定号，或原执行者是主人本人（主人本人的对外在 R10 直接放行，
                不会停在门前）；暂存记 ``failed``。
        """
        if not self._v2:
            raise RuntimeError("第一版命令总线没有门后执行")
        store = self._store()
        claimed = await store.claim(scope, deferral_id, decision_id=decision_id)
        if claimed is None:
            return CommandResult(ok=False, data={}, reason="already_handled")
        if claimed.decision_id is None or not commands_v3.resume_allowed(claimed, v3=self._v3):
            await store.finish(scope, deferral_id, state="failed", reason="bad_deferral")
            raise ValueError(f"暂存 {deferral_id} 没有判定号或原执行者是主人本人，不能门后执行")
        # 回到发起时的隔间与执行者（红线 2）：不能把组织隔间里发起的命令放到私人隔间跑
        actor_scope = Scope(scope.owner_id, claimed.compartment, claimed.actor)
        spec = self._commands.get(claimed.command)
        model = None if spec is None else _revalidate(spec, claimed.payload)
        if spec is None or model is None:
            reason = "command_missing" if spec is None else "payload_invalid"
            await store.finish(scope, deferral_id, state="failed", reason=reason)
            await self._gate.record(actor_scope, claimed.decision_id, outcome="failed",
                                    receipt_ref=None)
            return CommandResult(ok=False, data={}, decision_id=claimed.decision_id,
                                 reason=reason)
        context = CommandContext(labels=claimed.labels, origin=claimed.origin,
                                 decision_id=claimed.decision_id,
                                 idempotency_key=claimed.idempotency_key, basis=basis,
                                 deferred=True)
        return await self._run_deferred(spec, actor_scope, model, context, scope, deferral_id)

    async def _run_deferred(self, spec: CommandSpec, actor_scope: Scope, model: BaseModel,
                            context: CommandContext, scope: Scope,
                            deferral_id: str) -> CommandResult:
        """门后执行的最后两步：与放行后相同地调处理函数、留痕，再给暂存记终态。"""
        store = self._store()
        try:
            result = await self._run(spec, actor_scope, model, context)
        except Exception:
            # 对外的处理函数抛错：可能已经发出去了，暂存记结果不明，等人看
            await store.finish(scope, deferral_id, state="unknown", reason="handler_error")
            raise
        except BaseException:
            # 被取消：做到哪一步不清楚，屏蔽取消把「不明」记下来再往上抛
            with anyio.CancelScope(shield=True):
                await store.finish(scope, deferral_id, state="unknown", reason="cancelled")
            raise
        await store.finish(scope, deferral_id, state="done" if result.ok else "failed",
                           reason=None if result.ok else "handler_failed")
        return result

    def _store(self) -> DeferredStore:
        """第二版的暂存（构造时已保证有）。"""
        assert self._deferred is not None
        return self._deferred

    def _key(self) -> SealKey:
        """第二版的盖戳钥匙（构造时已保证有）。"""
        assert self._seal_key is not None
        return self._seal_key

    def _now(self) -> datetime:
        """第二版的当前时间（构造时已保证有时钟）。"""
        assert self._clock is not None
        return self._clock()

    async def _run(self, spec: CommandSpec, scope: Scope, model: BaseModel,
                   context: CommandContext) -> CommandResult:
        """调处理函数并按模块文档的规则留痕（done / failed / unknown）。"""
        decision_id = context.decision_id
        try:
            result: object = await spec.handler(scope, model, context)
        except Exception:
            # 对外、钱、审批、承诺：抛错时可能已经发出去了，结果不明
            outcome: Literal["done", "failed", "unknown"] = (
                "unknown" if spec.effect in _MAYBE_SENT else "failed")
            await self._gate.record(scope, decision_id, outcome=outcome, receipt_ref=None)
            raise
        except BaseException:
            # 被取消：动作做到哪一步不清楚，屏蔽取消把「不明」记下来再往上抛
            with anyio.CancelScope(shield=True):
                await self._gate.record(scope, decision_id, outcome="unknown", receipt_ref=None)
            raise
        if not isinstance(result, CommandResult):
            await self._gate.record(scope, decision_id, outcome="unknown", receipt_ref=None)
            raise TypeError(f"命令 {spec.name} 的处理函数要交回 CommandResult，"
                            f"却交回了 {type(result).__name__}")
        if result.ok and result.undo is None and _needs_undo(spec):
            await self._gate.record(scope, decision_id, outcome="failed", receipt_ref=None)
            raise UndoMissing(f"命令 {spec.name} 改了主人自己地盘里的东西（{spec.change}），"
                              "却没交回撤回句柄；有意不可撤回的请在 CommandSpec 里写 undoable=False")
        await self._gate.record(scope, decision_id, outcome="done" if result.ok else "failed",
                                receipt_ref=result.receipt_ref)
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
