"""声明式表单：「更多」里的手动兜底（规范第 6 节，红线 8）。

每个领域命令都带一份 ``FormSpec``，默认由入参模型经 ``form_from_model`` 自动导出。Web 端只按
``spec/forms/v1.schema.json`` 渲染 ``RenderedForm.as_json()``，不认识任何具体命令。

文案约定：字段文案写在 ``Field(json_schema_extra={"label": {"zh": ..., "en": ...}})`` 里，
或由 ``overrides`` 整条给出。中英缺一种就在导出时报错，不拿字段名凑数——「更多」不能半边没翻。
"""

from __future__ import annotations

import types
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any, Literal, Union, get_args, get_origin

from pydantic import SecretStr

from server.kernel.storage.ports import BlobRef

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import BaseModel
    from pydantic.fields import FieldInfo

FormKind = Literal["text", "textarea", "number", "bool", "date", "datetime",
                   "select", "multiselect", "file", "secret", "ref"]
"""第 6 节的十一种控件。"""

KINDS: tuple[FormKind, ...] = get_args(FormKind)
"""控件名，按规范顺序。"""

SECTIONS: tuple[str, ...] = ("files", "matters", "todos", "calendar", "reminders",
                             "people", "connections", "grants", "records", "settings")
"""「更多」的十栏。"""

LOCALES: tuple[str, ...] = ("zh", "en")
"""表单文案必须齐备的语言。"""

LONG_TEXT = 200
"""``max_length`` 超过它的字符串字段导出成多行文本。"""


def _check_label(owner: str, label: Mapping[str, str]) -> None:
    """文案中英都要有、都不能空；``owner`` 是报错时指明的字段或命令名。"""
    missing = [loc for loc in LOCALES if not label.get(loc)]
    if missing:
        raise ValueError(f"{owner} 的文案缺 {'、'.join(missing)}，中英都要给")


@dataclass(frozen=True)
class FormField:
    """表单里的一个字段。

    Attributes:
        name: 对应入参模型的字段名。
        kind: 控件。
        label: 文案，``{"zh": ..., "en": ...}``。
        required: 是否必填（入参模型里没有默认值即必填）。
        options: ``select`` / ``multiselect`` 的可选值。
        ref: ``ref`` 控件引用的集合名。
    """

    name: str
    kind: FormKind
    label: dict[str, str]
    required: bool
    options: tuple[str, ...] = ()
    ref: str | None = None

    def __post_init__(self) -> None:
        """校验控件名、文案、选项与引用彼此一致。"""
        if self.kind not in KINDS:
            raise ValueError(f"字段 {self.name} 的控件 {self.kind!r} 不在规范第 6 节里")
        _check_label(f"字段 {self.name}", self.label)
        if self.kind in ("select", "multiselect") and not self.options:
            raise ValueError(f"字段 {self.name} 是 {self.kind}，必须给 options")
        if (self.kind == "ref") != (self.ref is not None):
            raise ValueError(f"字段 {self.name}：只有 ref 控件带 ref，且 ref 控件必须带")


@dataclass(frozen=True)
class FormSpec:
    """一条命令在「更多」里的表单。

    Attributes:
        fields: 字段，由入参模型自动导出，可覆盖控件与文案。
        section: 归哪一栏，见 ``SECTIONS``。
        list_query: 这一栏列表用的查询名。
    """

    fields: tuple[FormField, ...]
    section: str
    list_query: str | None = None

    def __post_init__(self) -> None:
        """栏目必须是十栏之一，字段名不能重复。"""
        if self.section not in SECTIONS:
            raise ValueError(f"栏目 {self.section!r} 不在「更多」的十栏里：{SECTIONS}")
        names = [f.name for f in self.fields]
        if len(names) != len(set(names)):
            raise ValueError(f"表单字段重名：{names}")


@dataclass(frozen=True)
class RenderedField:
    """按某种语言渲染好的字段。"""

    name: str
    kind: FormKind
    label: str
    required: bool
    options: tuple[str, ...]
    ref: str | None


@dataclass(frozen=True)
class RenderedForm:
    """按某种语言渲染好的表单；``as_json()`` 合 ``spec/forms/v1.schema.json``。"""

    command: str
    title: str
    section: str
    list_query: str | None
    fields: tuple[RenderedField, ...]

    def as_json(self) -> dict[str, Any]:
        """导出成 Web 端渲染用的 JSON 形状。"""
        return {
            "command": self.command,
            "title": self.title,
            "section": self.section,
            "list_query": self.list_query,
            "fields": [
                {"name": f.name, "kind": f.kind, "label": f.label, "required": f.required,
                 "options": list(f.options), "ref": f.ref}
                for f in self.fields
            ],
        }


def resolve_locale(locale: str) -> str:
    """把 ``zh-CN``、``en_US`` 之类归到主语言；不认识的语言报错。"""
    primary = locale.replace("_", "-").split("-", 1)[0].lower()
    if primary not in LOCALES:
        raise ValueError(f"不支持的语言 {locale!r}，表单只有 {LOCALES}")
    return primary


def render_form(command: str, title: Mapping[str, str], form: FormSpec,
                locale: str) -> RenderedForm:
    """按 ``locale`` 渲染一份表单；``locale`` 须已经过 ``resolve_locale``。"""
    return RenderedForm(
        command=command,
        title=title[locale],
        section=form.section,
        list_query=form.list_query,
        fields=tuple(
            RenderedField(f.name, f.kind, f.label[locale], f.required, f.options, f.ref)
            for f in form.fields
        ),
    )


def form_from_model(model: type[BaseModel], *, section: str,
                    overrides: Mapping[str, FormField] = {}) -> FormSpec:
    """由入参模型导出表单。

    类型到控件：``str`` → text（``multiline`` 或 ``max_length`` > 200 → textarea）、
    ``int``/``float``/``Decimal`` → number、``bool`` → bool、``date`` → date、
    ``datetime`` → datetime、
    ``Literal``/``Enum`` → select、``list[Literal/Enum]`` → multiselect、``SecretStr`` → secret、
    ``BlobRef`` → file；``json_schema_extra={"ref": "<集合>"}`` → ref。可空类型按里面的类型算。
    没有默认值即必填。认不出的类型、缺中英文案、覆盖了不存在的字段，都报 ``ValueError``。
    """
    unknown = set(overrides) - set(model.model_fields)
    if unknown:
        raise ValueError(f"覆盖了 {model.__name__} 里不存在的字段：{sorted(unknown)}")
    fields: list[FormField] = []
    for name, info in model.model_fields.items():
        override = overrides.get(name)
        if override is not None:
            if override.name != name:
                raise ValueError(f"覆盖项 {name} 的 name 写成了 {override.name}")
            fields.append(override)
        else:
            fields.append(_field_from_info(name, info))
    return FormSpec(fields=tuple(fields), section=section)


def _extra_of(name: str, info: FieldInfo) -> dict[str, Any]:
    """读字段的 ``json_schema_extra``；写成函数的读不出来，报错。"""
    extra = info.json_schema_extra
    if extra is None:
        return {}
    if callable(extra):
        raise ValueError(f"字段 {name} 的 json_schema_extra 是函数，表单导出要字典")
    return dict(extra)


def _field_from_info(name: str, info: FieldInfo) -> FormField:
    """由一个模型字段导出表单字段。"""
    extra = _extra_of(name, info)
    label = extra.get("label")
    if not isinstance(label, dict):
        raise ValueError(f"字段 {name} 没给文案：json_schema_extra 里要有 label={{zh, en}}")
    ref = extra.get("ref")
    if ref is not None:
        return FormField(name, "ref", dict(label), info.is_required(), ref=str(ref))
    kind, options = _kind_of(name, info, multiline=bool(extra.get("multiline")))
    return FormField(name, kind, dict(label), info.is_required(), options=options)


def _unwrap_optional(name: str, annotation: Any) -> Any:
    """``X | None`` 取出 ``X``；多于一种非空类型的联合认不出控件。"""
    if get_origin(annotation) not in (Union, types.UnionType):
        return annotation
    inner = [arg for arg in get_args(annotation) if arg is not type(None)]
    if len(inner) != 1:
        raise ValueError(f"字段 {name} 的联合类型 {annotation!r} 没有对应控件")
    return inner[0]


def _choices(annotation: Any) -> tuple[str, ...] | None:
    """``Literal`` 或 ``Enum`` 的可选值；别的类型返回 None。

    表单只会交回字符串，所以 ``Literal`` 只认字符串值（``Literal[1]``、``Literal[True]`` 报错）；
    ``Enum`` 的值转成字符串后能不能被收下，登记命令时逐个校验。
    """
    if get_origin(annotation) is Literal:
        args = get_args(annotation)
        non_str = [arg for arg in args if not isinstance(arg, str)]
        if non_str:
            raise ValueError(f"Literal 的可选值 {non_str!r} 不是字符串，表单交回来过不了校验")
        return tuple(args)
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return tuple(str(member.value) for member in annotation)
    return None


_SCALARS: tuple[tuple[type, FormKind], ...] = (
    # 顺序要紧：bool 是 int 的子类，datetime 是 date 的子类，先判子类
    (SecretStr, "secret"),
    (BlobRef, "file"),
    (bool, "bool"),
    (int, "number"),
    (float, "number"),
    (Decimal, "number"),
    (datetime, "datetime"),
    (date, "date"),
)


def _kind_of(name: str, info: FieldInfo, *, multiline: bool) -> tuple[FormKind, tuple[str, ...]]:
    """由字段类型定控件与可选值。"""
    annotation = _unwrap_optional(name, info.annotation)
    if get_origin(annotation) is list:
        options = _choices(get_args(annotation)[0])
        if options is None:
            raise ValueError(f"字段 {name} 的列表元素不是 Literal/Enum，没有对应控件")
        return "multiselect", options
    options = _choices(annotation)
    if options is not None:
        return "select", options
    if annotation is str:
        return ("textarea" if multiline or _is_long(info) else "text"), ()
    for scalar, kind in _SCALARS:
        if isinstance(annotation, type) and issubclass(annotation, scalar):
            return kind, ()
    raise ValueError(f"字段 {name} 的类型 {annotation!r} 没有对应控件")


def _is_long(info: FieldInfo) -> bool:
    """字段的 ``max_length`` 约束是否超过 ``LONG_TEXT``。"""
    for constraint in info.metadata:
        limit = getattr(constraint, "max_length", None)
        if isinstance(limit, int) and limit > LONG_TEXT:
            return True
    return False
