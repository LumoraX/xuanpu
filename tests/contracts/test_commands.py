"""命令总线与声明式表单的契约测试（规范第 6 节）。

管家的工具与「更多」的表单走同一个 ``dispatch``：找命令、校验入参、拼 ``GateRequest``、
过闸，放行才调处理函数。这里用一个只记录请求的假闸门验证拼出来的请求。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

import pytest
from pydantic import BaseModel, Field, SecretStr

from server.kernel.commands import (
    CommandContext,
    CommandNotFound,
    CommandResult,
    CommandSpec,
    FormMissing,
    InMemoryCommandBus,
    QuerySpec,
)
from server.kernel.forms import FormField, FormSpec, form_from_model
from server.kernel.gate.ports import EffectClass, GateDecision, GateRequest, Origin, UndoHandle
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor, Scope
from server.kernel.storage.ports import BlobRef  # noqa: TC001 —— Pydantic运行时解析字段类型
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


def _label(zh: str, en: str) -> Any:
    """字段文案：中英两种都给全。"""
    return {"label": {"zh": zh, "en": en}}


class TodoInput(BaseModel):
    """新建待办的入参。"""

    title: str = Field(json_schema_extra=_label("标题", "Title"))
    due: datetime | None = Field(default=None, json_schema_extra=_label("截止", "Due"))


class Priority(StrEnum):
    """待办优先级。"""

    LOW = "low"
    HIGH = "high"


class RichInput(BaseModel):
    """覆盖全部可导出控件的入参。"""

    note: str = Field(json_schema_extra={**_label("备注", "Note"), "multiline": True})
    count: int = Field(json_schema_extra=_label("数量", "Count"))
    done: bool = Field(default=False, json_schema_extra=_label("完成", "Done"))
    priority: Priority = Field(json_schema_extra=_label("优先级", "Priority"))
    mood: Literal["calm", "busy"] = Field(json_schema_extra=_label("状态", "Mood"))
    tags: list[Literal["home", "work"]] = Field(
        default_factory=list, json_schema_extra=_label("标签", "Tags"))
    person: str = Field(json_schema_extra={**_label("联系人", "Person"), "ref": "people"})


class SecretInput(BaseModel):
    """含密钥与文件的入参。"""

    api_key: SecretStr = Field(json_schema_extra=_label("密钥", "API key"))
    attachment: BlobRef = Field(json_schema_extra=_label("附件", "Attachment"))


class RecordingGate:
    """只记录请求、按预设结论回答的假闸门。"""

    def __init__(self, verdict: Literal["allow", "confirm", "deny"] = "allow") -> None:
        """预设结论。"""
        self.verdict = verdict
        self.requests: list[GateRequest] = []
        self.records: list[tuple[str, str]] = []

    async def decide(self, request: GateRequest) -> GateDecision:
        """记下请求，给出预设结论。"""
        self.requests.append(request)
        reason = "" if self.verdict == "allow" else "闸门不放行"
        return GateDecision(self.verdict, reason, f"dec_{len(self.requests)}")

    async def record(self, scope: Scope, decision_id: str, *,
                     outcome: Literal["done", "failed", "unknown"],
                     receipt_ref: str | None) -> None:
        """记下结果。"""
        self.records.append((decision_id, outcome))

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """第一版用不到。"""

    async def settle(self, scope: Scope, decision_id: str, *, act: bool, reason: str) -> None:
        """总线测试用不到；补上是为了符合 ``Gate`` 协议。"""
        raise NotImplementedError("RecordingGate 不记久不回的结论")

    async def withdraw(self, scope: Scope, decision_id: str, *, reason: str) -> None:
        """总线测试用不到；补上是为了符合 ``Gate`` 协议。"""
        raise NotImplementedError("RecordingGate 不收回判定")


UNDO = UndoHandle("und_1", datetime(2026, 12, 31, tzinfo=UTC))
"""处理函数交回的撤回句柄：主人地盘里的改动成功后都要带。"""


def _handler(calls: list[BaseModel]) -> Callable[[Scope, BaseModel, CommandContext],
                                                 Awaitable[CommandResult]]:
    """造一个把入参记进 ``calls``、交回撤回句柄的处理函数。"""

    async def handle(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        calls.append(payload)
        return CommandResult(ok=True, data={"title": getattr(payload, "title", None)}, undo=UNDO)

    return handle


def _spec(calls: list[BaseModel], **changes: Any) -> CommandSpec:
    """造一条合法的新建待办命令，可覆盖任意字段。"""
    spec = CommandSpec(
        name="agenda.create_todo",
        input_model=TodoInput,
        handler=_handler(calls),
        form=form_from_model(TodoInput, section="todos"),
        effect=EffectClass.OWNER_DOMAIN,
        title={"zh": "新建待办", "en": "Create todo"},
        change="create",
    )
    return replace(spec, **changes)


def test_register_without_form_fails() -> None:
    """没有表单的命令登记失败：「更多」里必须能手动做完。"""
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(FormMissing):
        bus.register(_spec([], form=None))


def test_register_without_effect_fails() -> None:
    """没声明 effect 的命令登记失败。"""
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(ValueError, match="effect"):
        bus.register(_spec([], effect=None))


def test_register_requires_both_title_languages() -> None:
    """标题中英两种都要给，「更多」不能半边没翻。"""
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(ValueError, match="title"):
        bus.register(_spec([], title={"zh": "新建待办"}))


def test_register_twice_fails() -> None:
    """同名命令不能登记两次。"""
    bus = InMemoryCommandBus(RecordingGate())
    bus.register(_spec([]))
    with pytest.raises(ValueError, match="agenda.create_todo"):
        bus.register(_spec([]))


def test_form_from_model_maps_types() -> None:
    """str → text、可空 datetime → datetime 且非必填。"""
    form = form_from_model(TodoInput, section="todos")
    assert [(f.name, f.kind, f.required) for f in form.fields] == [
        ("title", "text", True), ("due", "datetime", False)]
    assert form.fields[0].label == {"zh": "标题", "en": "Title"}


def test_form_from_model_maps_all_kinds() -> None:
    """多行文本、数字、布尔、枚举、字面量、多选、引用都导出成对应控件。"""
    form = form_from_model(RichInput, section="todos")
    kinds = {f.name: (f.kind, f.required, f.options, f.ref) for f in form.fields}
    assert kinds == {
        "note": ("textarea", True, (), None),
        "count": ("number", True, (), None),
        "done": ("bool", False, (), None),
        "priority": ("select", True, ("low", "high"), None),
        "mood": ("select", True, ("calm", "busy"), None),
        "tags": ("multiselect", False, ("home", "work"), None),
        "person": ("ref", True, (), "people"),
    }


def test_secret_and_file_fields() -> None:
    """SecretStr → secret，BlobRef → file。"""
    form = form_from_model(SecretInput, section="connections")
    assert [(f.name, f.kind) for f in form.fields] == [
        ("api_key", "secret"), ("attachment", "file")]


def test_form_field_label_must_have_both_languages() -> None:
    """字段缺中英任何一种文案都在导出时报错，不拿字段名凑数。"""

    class HalfLabelled(BaseModel):
        """只给了中文文案。"""

        title: str = Field(json_schema_extra={"label": {"zh": "标题"}})

    with pytest.raises(ValueError, match="title"):
        form_from_model(HalfLabelled, section="todos")


def test_overrides_replace_field() -> None:
    """覆盖项整条替换导出的字段；覆盖不存在的字段报错。"""
    custom = FormField("title", "textarea", {"zh": "内容", "en": "Body"}, required=True)
    form = form_from_model(TodoInput, section="todos", overrides={"title": custom})
    assert form.fields[0] == custom
    with pytest.raises(ValueError, match="nope"):
        form_from_model(TodoInput, section="todos", overrides={"nope": custom})


def test_unsupported_field_type_fails() -> None:
    """认不出控件的字段类型在导出时报错。"""

    class Nested(BaseModel):
        """嵌套对象没有对应控件。"""

        extra: dict[str, str] = Field(json_schema_extra=_label("附加", "Extra"))

    with pytest.raises(ValueError, match="extra"):
        form_from_model(Nested, section="todos")


def test_section_must_be_known() -> None:
    """section 不在十栏里 → ValueError。"""
    with pytest.raises(ValueError, match="bogus"):
        form_from_model(TodoInput, section="bogus")
    with pytest.raises(ValueError, match="bogus"):
        FormSpec(fields=(), section="bogus")


async def test_owner_dispatch_is_owner_said() -> None:
    """主人本人调用：origin 恒为 OWNER_SAID，labels 缺省 (OWNER_LABEL,)。"""
    gate, calls = RecordingGate(), []
    bus = InMemoryCommandBus(gate)
    bus.register(_spec(calls))
    result = await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "买菜"},
                                idempotency_key="k1")
    assert result.ok and result.data == {"title": "买菜"}
    (request,) = gate.requests
    assert request.origin is Origin.OWNER_SAID
    assert request.input_labels == (OWNER_LABEL,)
    assert request.effect is EffectClass.OWNER_DOMAIN
    assert request.action == "agenda.create_todo"
    assert request.target is None
    assert request.summary == "新建待办"
    assert request.idempotency_key == "k1"
    assert gate.records == [("dec_1", "done")]


async def test_owner_dispatch_rejects_other_origin() -> None:
    """主人本人调用却说来源不是主人：自相矛盾，直接报错。"""
    bus = InMemoryCommandBus(RecordingGate())
    bus.register(_spec([]))
    with pytest.raises(ValueError, match="origin"):
        await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"},
                           origin=Origin.BUTLER_DRAFTED)


async def test_butler_dispatch_without_labels_counts_as_external() -> None:
    """管家调用不传 labels → 按含外部内容算。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([]))
    butler = scope_for("own_a", Actor("butler", "butler"))
    await bus.dispatch(butler, "agenda.create_todo", {"title": "x"}, origin=Origin.BUTLER_DRAFTED)
    (request,) = gate.requests
    assert EXTERNAL_LABEL in request.input_labels
    assert request.origin is Origin.BUTLER_DRAFTED


async def test_butler_dispatch_passes_labels_through() -> None:
    """管家如实传的标签原样进闸门。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([]))
    butler = scope_for("own_a", Actor("butler", "butler"))
    await bus.dispatch(butler, "agenda.create_todo", {"title": "x"},
                       labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED)
    assert gate.requests[0].input_labels == (OWNER_LABEL,)


async def test_non_owner_dispatch_requires_origin() -> None:
    """不是主人本人时 origin 必须如实传。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([]))
    butler = scope_for("own_a", Actor("butler", "butler"))
    with pytest.raises(ValueError, match="origin"):
        await bus.dispatch(butler, "agenda.create_todo", {"title": "x"})
    assert gate.requests == []


async def test_change_and_touches_flow_into_gate() -> None:
    """CommandSpec 的 change、touches 原样进 GateRequest。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], change="delete", touches=frozenset({"soul"})))
    await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"})
    (request,) = gate.requests
    assert request.change == "delete"
    assert request.touches == frozenset({"soul"})


async def test_denied_command_does_not_run() -> None:
    """闸门 deny → 处理函数不调，ok=False，带理由与判定号。"""
    gate, calls = RecordingGate("deny"), []
    bus = InMemoryCommandBus(gate)
    bus.register(_spec(calls))
    result = await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"})
    assert calls == []
    assert not result.ok and result.reason
    assert result.decision_id == "dec_1"


async def test_confirm_stops_before_gate() -> None:
    """闸门要主人定 → 处理函数不调，带判定号等主人拍板。"""
    gate, calls = RecordingGate("confirm"), []
    bus = InMemoryCommandBus(gate)
    bus.register(_spec(calls))
    result = await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"})
    assert calls == [] and not result.ok and result.decision_id == "dec_1"


async def test_invalid_input_returns_reason_without_gate() -> None:
    """入参不合法：不过闸、不调处理函数，返回 ok=False 与理由，理由里不回显入参。"""
    gate, calls = RecordingGate(), []
    bus = InMemoryCommandBus(gate)
    bus.register(_spec(calls))
    result = await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"due": "sk-secret"})
    assert not result.ok and result.reason and "title" in result.reason
    assert "sk-secret" not in result.reason
    assert gate.requests == [] and calls == []


async def test_handler_failure_is_recorded() -> None:
    """处理函数抛错：留痕记 failed，异常照常抛出。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)

    async def boom(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        raise RuntimeError("坏了")

    bus.register(_spec([], handler=boom))
    with pytest.raises(RuntimeError):
        await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"})
    assert gate.records == [("dec_1", "failed")]


async def test_cancelled_handler_is_recorded_unknown() -> None:
    """处理函数被取消：做到哪一步不清楚，留痕记 unknown。"""
    import anyio

    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)

    async def hang(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        await anyio.sleep_forever()
        raise AssertionError("不该走到这里")

    bus.register(_spec([], handler=hang))
    with anyio.move_on_after(0.01):
        await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"})
    assert gate.records == [("dec_1", "unknown")]


async def test_dispatch_unknown_command() -> None:
    """没登记的命令 → CommandNotFound。"""
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(CommandNotFound):
        await bus.dispatch(scope_for("own_a"), "agenda.nope", {})


class TodoListParams(BaseModel):
    """列待办的查询参数。"""

    limit: int = 10


async def test_query_runs_registered_handler() -> None:
    """查询按名字找到处理函数，参数经模型校验；没登记的报 CommandNotFound。"""
    bus = InMemoryCommandBus(RecordingGate())

    async def list_todos(scope: Scope, params: BaseModel) -> Any:
        assert isinstance(params, TodoListParams)
        return {"owner": scope.owner_id, "limit": params.limit}

    bus.register_query(QuerySpec("agenda.list_todos", TodoListParams, list_todos))
    assert await bus.query(scope_for("own_a"), "agenda.list_todos", {"limit": 3}) == {
        "owner": "own_a", "limit": 3}
    with pytest.raises(CommandNotFound):
        await bus.query(scope_for("own_a"), "agenda.nope", {})


def test_forms_are_localized() -> None:
    """forms(locale) 按语言出文案；不认识的语言报错。"""
    bus = InMemoryCommandBus(RecordingGate())
    bus.register(_spec([]))
    (zh,) = bus.forms("zh-CN")
    assert zh.title == "新建待办" and zh.fields[0].label == "标题"
    (en,) = bus.forms("en")
    assert en.title == "Create todo" and en.fields[1].label == "Due"
    with pytest.raises(ValueError, match="fr"):
        bus.forms("fr")


def test_rendered_forms_match_schema() -> None:
    """每个 bus.forms("en") 都过 spec/forms/v1.schema.json。"""
    import json
    from importlib.resources import files

    import jsonschema

    schema = json.loads((files("spec") / "forms" / "v1.schema.json").read_text(encoding="utf-8"))
    bus = InMemoryCommandBus(RecordingGate())
    bus.register(_spec([]))
    bus.register(_spec([], name="agenda.rich", input_model=RichInput,
                       form=replace(form_from_model(RichInput, section="todos"),
                                    list_query="agenda.list_todos")))
    bus.register(_spec([], name="connections.add_key", input_model=SecretInput,
                       form=form_from_model(SecretInput, section="connections")))
    forms = bus.forms("en")
    assert len(forms) == 3
    for form in forms:
        jsonschema.validate(form.as_json(), schema)


class OutwardGate(RecordingGate):
    """照判定表 R4、R5 回答对外动作的假闸门：发给自己放行，发给别人拒绝。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """记下请求，按 R4/R5 判定；别的一律 R9 拒绝。"""
        self.requests.append(request)
        decision_id = f"dec_{len(self.requests)}"
        if request.effect is EffectClass.OUTWARD and request.target == "self":
            return GateDecision("allow", "", decision_id)
        return GateDecision("deny", "第一版不替主人对外发送", decision_id)


class NoteInput(BaseModel):
    """发一条消息的入参。"""

    to: str = Field(json_schema_extra=_label("收件人", "To"))
    body: str = Field(json_schema_extra=_label("内容", "Body"))


def _outward(**changes: Any) -> CommandSpec:
    """造一条对外发消息的命令。"""
    fields: dict[str, Any] = {
        "name": "messages.send", "input_model": NoteInput, "effect": EffectClass.OUTWARD,
        "form": form_from_model(NoteInput, section="people"),
        "title": {"zh": "发消息", "en": "Send message"}}
    return _spec([], **{**fields, **changes})


async def test_outward_to_self_reaches_gate_as_self() -> None:
    """target="self" 的对外命令：GateRequest.target 是 self，按 R4 放行。"""
    gate = OutwardGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_outward(target="self"))
    result = await bus.dispatch(scope_for("own_a"), "messages.send", {"to": "我", "body": "hi"})
    assert gate.requests[0].target == "self"
    assert result.ok


async def test_target_field_passes_payload_value() -> None:
    """target_field 指定的入参字段值成为 GateRequest.target，按 R5 拒绝。"""
    gate = OutwardGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_outward(target_field="to"))
    result = await bus.dispatch(scope_for("own_a"), "messages.send",
                                {"to": "zhang@example.com", "body": "hi"})
    assert gate.requests[0].target == "zhang@example.com"
    assert not result.ok


async def test_owner_domain_has_no_target_unless_declared() -> None:
    """没声明目标的命令，GateRequest.target 是 None。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([]))
    await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"})
    assert gate.requests[0].target is None


@pytest.mark.parametrize(("changes", "match"), [
    ({"target": "self", "target_field": "to"}, "target"),
    ({"target_field": "nope"}, "nope"),
    ({"effect": EffectClass.MODEL_CALL, "change": "none"}, "purpose"),
    ({"effect": EffectClass.SEARCH, "change": "none"}, "purpose"),
])
def test_register_rejects_bad_target_or_purpose(changes: dict[str, Any], match: str) -> None:
    """目标二选一、目标字段要在入参里、调模型与搜索要带用途。"""
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(ValueError, match=match):
        bus.register(_outward(**changes))


async def test_purpose_flows_into_gate() -> None:
    """CommandSpec.purpose 原样进 GateRequest。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([], effect=EffectClass.MODEL_CALL, purpose=UsagePurpose.OWNER_TASK,
                       change="none"))
    await bus.dispatch(scope_for("own_a"), "agenda.create_todo", {"title": "x"})
    assert gate.requests[0].purpose is UsagePurpose.OWNER_TASK


def test_non_string_literal_options_fail() -> None:
    """Literal[1, 2]、Literal[True] 交回来的是字符串，过不了校验：导出时报错。"""

    class IntChoice(BaseModel):
        """整数字面量。"""

        level: Literal[1, 2] = Field(json_schema_extra=_label("级别", "Level"))

    class BoolChoice(BaseModel):
        """布尔字面量。"""

        flag: Literal[True] = Field(json_schema_extra=_label("标记", "Flag"))

    for model in (IntChoice, BoolChoice):
        with pytest.raises(ValueError, match="不是字符串"):
            form_from_model(model, section="todos")


def test_enum_options_must_round_trip() -> None:
    """IntEnum 的字符串值能被收下，照常登记；值不是字符串的普通 Enum 过不了，登记报错。"""
    from enum import Enum, IntEnum

    class Level(IntEnum):
        """整数枚举：pydantic 宽松模式收 "1"。"""

        LOW = 1

    class Raw(Enum):
        """普通枚举：只认原值 1，不认 "1"。"""

        LOW = 1

    class LevelInput(BaseModel):
        """整数枚举字段。"""

        level: Level = Field(json_schema_extra=_label("级别", "Level"))

    class RawInput(BaseModel):
        """普通枚举字段。"""

        level: Raw = Field(json_schema_extra=_label("级别", "Level"))

    bus = InMemoryCommandBus(RecordingGate())
    bus.register(_spec([], name="agenda.level", input_model=LevelInput,
                       form=form_from_model(LevelInput, section="todos")))
    with pytest.raises(ValueError, match="可选值"):
        bus.register(_spec([], name="agenda.raw", input_model=RawInput,
                           form=form_from_model(RawInput, section="todos")))


def test_hand_written_options_must_round_trip() -> None:
    """手写覆盖的可选值不在入参的字面量里：登记报错。"""
    bad = FormField("mood", "select", {"zh": "状态", "en": "Mood"}, required=True,
                    options=("calm", "angry"))
    form = form_from_model(RichInput, section="todos", overrides={"mood": bad})
    bus = InMemoryCommandBus(RecordingGate())
    with pytest.raises(ValueError, match="angry"):
        bus.register(_spec([], name="agenda.rich", input_model=RichInput, form=form))


async def test_butler_empty_labels_count_as_external() -> None:
    """非主人传了空标签，和没传一样按含外部内容算。"""
    gate = RecordingGate()
    bus = InMemoryCommandBus(gate)
    bus.register(_spec([]))
    butler = scope_for("own_a", Actor("butler", "butler"))
    await bus.dispatch(butler, "agenda.create_todo", {"title": "x"},
                       labels=[], origin=Origin.BUTLER_DRAFTED)
    assert EXTERNAL_LABEL in gate.requests[0].input_labels


async def test_missing_origin_checked_before_input() -> None:
    """非主人没传 origin：入参再坏也先报 origin。"""
    bus = InMemoryCommandBus(RecordingGate())
    bus.register(_spec([]))
    butler = scope_for("own_a", Actor("butler", "butler"))
    with pytest.raises(ValueError, match="origin"):
        await bus.dispatch(butler, "agenda.create_todo", {"due": "bad"})


def test_type_hints_resolve_at_runtime() -> None:
    """GateRequest 与 CommandSpec 的标注在运行时都解析得出来。"""
    from typing import get_type_hints

    from server.kernel.commands import Change as CommandsChange
    from server.kernel.gate.ports import Change

    gate_hints = get_type_hints(GateRequest)
    assert gate_hints["purpose"] == UsagePurpose | None
    assert gate_hints["change"] == Change
    assert CommandsChange is Change
    spec_hints = get_type_hints(CommandSpec)
    assert spec_hints["effect"] is EffectClass
    assert spec_hints["purpose"] == UsagePurpose | None
