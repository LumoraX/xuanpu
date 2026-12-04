"""独立插件 Settings 的纯领域规则：解析 settings.schema.json、安全正则、双端强校验与渲染。

严格无 IO（满足 ``domain_no_io`` 边界合约）：
- 支持 ``integer`` / ``number`` / ``string`` / ``boolean`` / ``array`` 严格类型判定；
- 支持 ``email`` / ``uri`` / ``hostname`` / ``ipv4`` / ``uuid`` / ``date`` / ``date-time`` 语义格式；
- 支持安全 ``pattern``（拒绝反向引用、零宽断言与嵌套量词 ReDoS）与双语 ``x-pattern-message``；
- 敏感字段（``x-secret: true``）永不写入普通值、渲染结果中 ``value`` 恒为 ``None``。
"""

from __future__ import annotations

import hashlib
import ipaddress
import math
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

from server.kernel.errors import InvalidRequestError

__all__ = [
    "SUPPORTED_FORMATS",
    "SUPPORTED_TYPES",
    "FieldSpec",
    "PluginSettingsSchema",
    "PluginSettingsValidationError",
    "ValidatedPluginSettings",
    "build_plugin_env",
    "parse_plugin_settings_schema",
    "plugin_secret_name",
    "render_plugin_settings",
    "validate_plugin_id",
    "validate_settings_values",
]

FieldType = Literal["integer", "number", "string", "boolean", "array"]
FieldFormat = Literal["email", "uri", "hostname", "ipv4", "uuid", "date", "date-time"]

SUPPORTED_TYPES: frozenset[str] = frozenset({"integer", "number", "string", "boolean", "array"})
SUPPORTED_FORMATS: frozenset[str] = frozenset(
    {"email", "uri", "hostname", "ipv4", "uuid", "date", "date-time"}
)

_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,127}$")
_EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*"
    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$"
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# 安全正则守卫：拒绝反向引用、零宽断言与典型嵌套量词（防 ReDoS）
_UNSAFE_REGEX_BACKREF = re.compile(r"\\[1-9]")
_UNSAFE_REGEX_LOOKAROUND = re.compile(r"\(\?(?:=|!|<=|<!)")
_UNSAFE_REGEX_NESTED_QUANT = re.compile(r"\([^)]*[+*][^)]*\)[+*{]")


class PluginSettingsValidationError(InvalidRequestError):
    """插件 Settings 字段校验失败：附带逐字段错误映射供前端高亮。"""

    code = "invalid_plugin_settings"

    def __init__(self, field_errors: Mapping[str, str]) -> None:
        """汇总字段级错误。"""
        self.field_errors: dict[str, str] = dict(field_errors)
        summary = "；".join(f"{k}: {v}" for k, v in self.field_errors.items())
        super().__init__(f"插件设置校验未通过：{summary}")


@dataclass(frozen=True)
class FieldSpec:
    """插件设置里的单个字段定义。"""

    name: str
    type: FieldType
    label: dict[str, str]
    description: dict[str, str]
    env: str
    secret: bool
    required: bool
    group: str | None = None
    default: Any = None
    format: FieldFormat | None = None
    pattern: str | None = None
    pattern_message: dict[str, str] | None = None
    minimum: float | None = None
    maximum: float | None = None
    multiple_of: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    enum: tuple[str, ...] = ()
    min_items: int | None = None
    max_items: int | None = None
    unique_items: bool = False


@dataclass(frozen=True)
class PluginSettingsSchema:
    """解析并校验通过的插件 settings.schema.json。"""

    title: str
    description: str
    fields: tuple[FieldSpec, ...]
    raw: dict[str, Any]

    def field(self, name: str) -> FieldSpec | None:
        """按字段名取定义。"""
        for item in self.fields:
            if item.name == name:
                return item
        return None


@dataclass(frozen=True)
class ValidatedPluginSettings:
    """后端校验通过后的分流结果：普通配置与本次更新的敏感凭据。"""

    plain_values: dict[str, Any]
    secret_updates: dict[str, str]
    configured_secrets: tuple[str, ...]


def validate_plugin_id(plugin_id: str) -> str:
    """校验插件标识（小写字母开头，仅含小写字母、数字、连字符，最长 63）。"""
    if not _PLUGIN_ID_RE.match(plugin_id):
        raise InvalidRequestError(f"插件标识不合法：{plugin_id!r}")
    return plugin_id


def plugin_secret_name(plugin_id: str, field_name: str) -> str:
    """生成符合 SecretVault 命名规范（^[a-z][a-z0-9-]{0,62}$）的确定性密钥名。"""
    digest = hashlib.sha256(f"{plugin_id}\x00{field_name}".encode()).hexdigest()[:32]
    return f"ps-{digest}"


def _locale_key(locale: str) -> str:
    """将语言标识归到 zh / en。"""
    primary = locale.replace("_", "-").split("-", 1)[0].lower()
    if primary not in ("zh", "en"):
        raise InvalidRequestError(f"不支持的语言：{locale!r}")
    return primary


def _parse_bilingual(raw: Any, owner: str) -> dict[str, str]:
    """解析中英双语文案（支持 zh-CN/en-US 或 zh/en 键），缺任一语种即报错。"""
    if not isinstance(raw, Mapping):
        raise InvalidRequestError(f"{owner} 必须是包含中英文案的对象")
    zh = str(raw.get("zh-CN") or raw.get("zh") or "").strip()
    en = str(raw.get("en-US") or raw.get("en") or "").strip()
    if not zh or not en:
        raise InvalidRequestError(f"{owner} 必须同时提供中英文文案")
    return {"zh": zh, "en": en}


def _check_safe_regex(pattern: str, field_name: str) -> None:
    """校验 pattern 为合法且安全的正则（禁止反向引用、零宽断言与嵌套量词 ReDoS）。"""
    if len(pattern) > 512:
        raise InvalidRequestError(f"字段 {field_name} 的 pattern 过长（超过 512 字符）")
    if (
        _UNSAFE_REGEX_BACKREF.search(pattern)
        or _UNSAFE_REGEX_LOOKAROUND.search(pattern)
        or _UNSAFE_REGEX_NESTED_QUANT.search(pattern)
    ):
        raise InvalidRequestError(f"字段 {field_name} 的 pattern 包含不安全的正则特性")
    try:
        re.compile(pattern)
    except re.error as exc:
        raise InvalidRequestError(f"字段 {field_name} 的 pattern 不是合法正则：{exc}") from None


def _opt_number(prop: Mapping[str, Any], key: str, field_name: str) -> float | None:
    """提取可选数值边界。"""
    val = prop.get(key)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
        raise InvalidRequestError(f"字段 {field_name} 的 {key} 必须是有限数值")
    return float(val)


def _opt_nonneg_int(prop: Mapping[str, Any], key: str, field_name: str) -> int | None:
    """提取可选非负整数边界。"""
    val = prop.get(key)
    if val is None:
        return None
    if isinstance(val, bool) or not isinstance(val, int) or val < 0:
        raise InvalidRequestError(f"字段 {field_name} 的 {key} 必须是非负整数")
    return val


def _parse_field(name: str, prop: Any, *, required: bool) -> FieldSpec:
    """解析并校验单个属性定义。"""
    if not isinstance(prop, Mapping):
        raise InvalidRequestError(f"字段 {name} 定义必须是对象")
    raw_type = prop.get("type")
    if not isinstance(raw_type, str) or raw_type not in SUPPORTED_TYPES:
        raise InvalidRequestError(f"字段 {name} 的 type {raw_type!r} 不在支持列表内")
    field_type: FieldType = raw_type  # type: ignore[assignment]

    label = _parse_bilingual(prop.get("x-label"), f"字段 {name} 的 x-label")
    description = _parse_bilingual(prop.get("x-description"), f"字段 {name} 的 x-description")

    env = prop.get("x-env")
    if not isinstance(env, str) or not _ENV_NAME_RE.match(env):
        raise InvalidRequestError(f"字段 {name} 缺少合法的 x-env 环境变量名")

    secret = prop.get("x-secret")
    if not isinstance(secret, bool):
        raise InvalidRequestError(f"字段 {name} 的 x-secret 必须是布尔值")
    if secret and prop.get("writeOnly") is not True:
        raise InvalidRequestError(f"敏感字段 {name} 必须同时声明 writeOnly: true")
    if secret and field_type != "string":
        raise InvalidRequestError(f"敏感字段 {name} 的 type 必须是 string")

    raw_format = prop.get("format")
    field_format: FieldFormat | None = None
    if raw_format is not None:
        if not isinstance(raw_format, str) or raw_format not in SUPPORTED_FORMATS:
            raise InvalidRequestError(f"字段 {name} 不支持的 format：{raw_format!r}")
        if field_type != "string":
            raise InvalidRequestError(f"字段 {name} 仅 string 类型支持 format")
        field_format = raw_format  # type: ignore[assignment]

    raw_pattern = prop.get("pattern")
    pattern: str | None = None
    if raw_pattern is not None:
        if not isinstance(raw_pattern, str) or field_type != "string":
            raise InvalidRequestError(f"字段 {name} 的 pattern 仅适用于 string 类型")
        _check_safe_regex(raw_pattern, name)
        pattern = raw_pattern

    pattern_message = (
        _parse_bilingual(prop.get("x-pattern-message"), f"字段 {name} 的 x-pattern-message")
        if "x-pattern-message" in prop and prop["x-pattern-message"] is not None
        else None
    )

    enum_vals: tuple[str, ...] = ()
    if field_type == "string" and "enum" in prop:
        raw_enum = prop["enum"]
        if not isinstance(raw_enum, list) or not raw_enum or not all(
            isinstance(x, str) for x in raw_enum
        ):
            raise InvalidRequestError(f"字段 {name} 的 enum 必须是非空字符串数组")
        enum_vals = tuple(raw_enum)
    elif field_type == "array":
        items = prop.get("items")
        if not isinstance(items, Mapping) or items.get("type") != "string":
            raise InvalidRequestError(f"数组字段 {name} 的 items.type 必须是 string")
        if "enum" in items:
            raw_item_enum = items["enum"]
            if not isinstance(raw_item_enum, list) or not raw_item_enum or not all(
                isinstance(x, str) for x in raw_item_enum
            ):
                raise InvalidRequestError(f"数组字段 {name} 的 items.enum 必须是非空字符串数组")
            enum_vals = tuple(raw_item_enum)

    raw_group = prop.get("x-group")
    if raw_group is not None and (not isinstance(raw_group, str) or not raw_group.strip()):
        raise InvalidRequestError(f"字段 {name} 的 x-group 必须是非空字符串")

    return FieldSpec(
        name=name,
        type=field_type,
        label=label,
        description=description,
        env=env,
        secret=secret,
        required=required,
        group=raw_group.strip() if isinstance(raw_group, str) else None,
        default=None if secret else prop.get("default"),
        format=field_format,
        pattern=pattern,
        pattern_message=pattern_message,
        minimum=_opt_number(prop, "minimum", name),
        maximum=_opt_number(prop, "maximum", name),
        multiple_of=_opt_number(prop, "multipleOf", name),
        min_length=_opt_nonneg_int(prop, "minLength", name),
        max_length=_opt_nonneg_int(prop, "maxLength", name),
        enum=enum_vals,
        min_items=_opt_nonneg_int(prop, "minItems", name),
        max_items=_opt_nonneg_int(prop, "maxItems", name),
        unique_items=bool(prop.get("uniqueItems", False)),
    )


def parse_plugin_settings_schema(raw: Mapping[str, Any]) -> PluginSettingsSchema:
    """解析并严格校验一份插件 ``settings.schema.json``。"""
    if not isinstance(raw, Mapping) or raw.get("type") != "object":
        raise InvalidRequestError("settings.schema.json 顶层 type 必须是 object")
    if raw.get("additionalProperties") is not False:
        raise InvalidRequestError("settings.schema.json 必须显式声明 additionalProperties: false")

    title = str(raw.get("title") or "").strip()
    if not title:
        raise InvalidRequestError("settings.schema.json 缺少 title")
    description = str(raw.get("description") or "").strip()

    props = raw.get("properties")
    if not isinstance(props, Mapping) or not props:
        raise InvalidRequestError("settings.schema.json 缺少非空 properties")
    raw_required = raw.get("required", [])
    if not isinstance(raw_required, list) or not all(isinstance(r, str) for r in raw_required):
        raise InvalidRequestError("settings.schema.json 的 required 必须是字符串数组")
    required_set = set(raw_required)
    unknown_req = required_set - set(props.keys())
    if unknown_req:
        raise InvalidRequestError(f"required 包含未定义字段：{sorted(unknown_req)}")

    fields: list[FieldSpec] = []
    seen_envs: set[str] = set()
    for fname, fprop in props.items():
        if not isinstance(fname, str) or not fname:
            raise InvalidRequestError("属性名必须是非空字符串")
        spec = _parse_field(fname, fprop, required=fname in required_set)
        if spec.env in seen_envs:
            raise InvalidRequestError(f"环境变量名 {spec.env} 在 schema 中重复绑定")
        seen_envs.add(spec.env)
        fields.append(spec)

    return PluginSettingsSchema(
        title=title,
        description=description,
        fields=tuple(fields),
        raw=dict(raw),
    )


def _check_format(fmt: FieldFormat, value: str, loc: str) -> str | None:
    """校验字符串语义格式，返回本地化错误文案或 None。"""
    if fmt == "email":
        if _CONTROL_RE.search(value) or not _EMAIL_RE.match(value):
            return "请输入合法的邮箱地址" if loc == "zh" else "Enter a valid email address"
        return None
    if fmt == "uri":
        if _CONTROL_RE.search(value) or any(ch.isspace() for ch in value):
            return "请输入合法的 URL 地址" if loc == "zh" else "Enter a valid URL"
        parts = urlsplit(value)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return "请输入以 http:// 或 https:// 开头的合法地址" if loc == "zh" else (
                "Enter a valid http:// or https:// URL"
            )
        try:
            _ = parts.port
        except ValueError:
            return "URL 端口号不合法" if loc == "zh" else "Invalid port in URL"
        return None
    if fmt == "hostname":
        if not _HOSTNAME_RE.match(value):
            return "请输入合法的主机名" if loc == "zh" else "Enter a valid hostname"
        return None
    if fmt == "ipv4":
        try:
            ipaddress.IPv4Address(value)
        except ValueError:
            return "请输入合法的 IPv4 地址" if loc == "zh" else "Enter a valid IPv4 address"
        return None
    if fmt == "uuid":
        try:
            uuid.UUID(value)
        except ValueError:
            return "请输入合法的 UUID" if loc == "zh" else "Enter a valid UUID"
        return None
    if fmt == "date":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return "请输入 YYYY-MM-DD 格式日期" if loc == "zh" else "Enter a YYYY-MM-DD date"
        try:
            date.fromisoformat(value)
        except ValueError:
            return "日期无效" if loc == "zh" else "Invalid calendar date"
        return None
    # date-time（要求带时区）
    cleaned = f"{value[:-1]}+00:00" if value.endswith(("Z", "z")) else value
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return "请输入带时区的 ISO-8601 日期时间" if loc == "zh" else "Enter a valid RFC 3339 date-time"
    if dt.tzinfo is None or dt.utcoffset() is None:
        return "日期时间必须包含时区" if loc == "zh" else "Date-time must include a timezone"
    return None


def _check_numeric(spec: FieldSpec, value: Any, loc: str) -> str | None:
    """校验 integer / number 的严格类型与上下界。"""
    if spec.type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return "必须是整数" if loc == "zh" else "Must be an integer"
    elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return "必须是有效数字" if loc == "zh" else "Must be a valid number"

    num = float(value)
    if spec.minimum is not None and num < spec.minimum:
        return (
            f"不能小于 {spec.minimum:g}" if loc == "zh" else f"Must be at least {spec.minimum:g}"
        )
    if spec.maximum is not None and num > spec.maximum:
        return (
            f"不能大于 {spec.maximum:g}" if loc == "zh" else f"Must be at most {spec.maximum:g}"
        )
    if spec.multiple_of is not None and spec.multiple_of > 0:
        ratio = num / spec.multiple_of
        if abs(ratio - round(ratio)) > 1e-9:
            return (
                f"必须是 {spec.multiple_of:g} 的倍数"
                if loc == "zh"
                else f"Must be a multiple of {spec.multiple_of:g}"
            )
    return None


def _check_string(spec: FieldSpec, value: Any, loc: str) -> str | None:
    """校验 string 的严格类型、长度、枚举、语义格式与正则。"""
    if not isinstance(value, str):
        return "必须是字符串" if loc == "zh" else "Must be a string"
    if spec.secret and _CONTROL_RE.search(value):
        return "不能包含换行或控制字符" if loc == "zh" else "Must not contain control characters"
    if spec.min_length is not None and len(value) < spec.min_length:
        return (
            f"长度不能少于 {spec.min_length} 个字符"
            if loc == "zh"
            else f"Must be at least {spec.min_length} characters"
        )
    if spec.max_length is not None and len(value) > spec.max_length:
        return (
            f"长度不能超过 {spec.max_length} 个字符"
            if loc == "zh"
            else f"Must be at most {spec.max_length} characters"
        )
    if spec.enum and value not in spec.enum:
        return "必须从允许选项中选择" if loc == "zh" else "Must be one of the allowed options"
    if spec.format is not None:
        fmt_err = _check_format(spec.format, value, loc)
        if fmt_err is not None:
            return fmt_err
    if spec.pattern is not None and re.search(spec.pattern, value) is None:
        if spec.pattern_message is not None:
            return spec.pattern_message[loc]
        return "格式不符合规则要求" if loc == "zh" else "Does not match the required format"
    return None


def _check_array(spec: FieldSpec, value: Any, loc: str) -> str | None:
    """校验字符串数组字段。"""
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return "必须是字符串列表" if loc == "zh" else "Must be a list of strings"
    if spec.min_items is not None and len(value) < spec.min_items:
        return (
            f"至少选择 {spec.min_items} 项"
            if loc == "zh"
            else f"Select at least {spec.min_items} items"
        )
    if spec.max_items is not None and len(value) > spec.max_items:
        return (
            f"最多选择 {spec.max_items} 项"
            if loc == "zh"
            else f"Select at most {spec.max_items} items"
        )
    if spec.unique_items and len(set(value)) != len(value):
        return "选项不能重复" if loc == "zh" else "Items must be unique"
    if spec.enum and any(item not in spec.enum for item in value):
        return "包含不在允许列表内的选项" if loc == "zh" else "Contains an unsupported option"
    return None


def validate_settings_values(
    schema: PluginSettingsSchema,
    values: Mapping[str, Any],
    *,
    existing_secrets: frozenset[str] = frozenset(),
    locale: str = "zh",
) -> ValidatedPluginSettings:
    """对提交的设置值执行权威服务端校验，并分流为普通值与敏感密钥更新。"""
    loc = _locale_key(locale)
    if not isinstance(values, Mapping):
        raise PluginSettingsValidationError({"_form": "提交内容必须是对象" if loc == "zh" else "Must be an object"})

    known_names = {f.name for f in schema.fields}
    errors: dict[str, str] = {}
    for key in values:
        if key not in known_names:
            errors[str(key)] = "未定义的配置字段" if loc == "zh" else "Unknown setting field"

    plain_values: dict[str, Any] = {}
    secret_updates: dict[str, str] = {}
    configured_secrets = set(existing_secrets)

    for spec in schema.fields:
        provided = spec.name in values and values[spec.name] is not None
        raw_val = values.get(spec.name)
        is_empty_str = isinstance(raw_val, str) and raw_val == ""

        if spec.secret:
            if not provided or is_empty_str:
                if spec.required and spec.name not in existing_secrets:
                    errors[spec.name] = "此项为必填" if loc == "zh" else "This field is required"
                continue
            err = _check_string(spec, raw_val, loc)
            if err is not None:
                errors[spec.name] = err
            elif isinstance(raw_val, str):
                secret_updates[spec.name] = raw_val
                configured_secrets.add(spec.name)
            continue

        if not provided or (spec.type == "string" and is_empty_str):
            if spec.default is not None:
                plain_values[spec.name] = spec.default
            elif spec.required:
                errors[spec.name] = "此项为必填" if loc == "zh" else "This field is required"
            continue

        if spec.type in ("integer", "number"):
            err = _check_numeric(spec, raw_val, loc)
        elif spec.type == "boolean":
            err = (
                None
                if isinstance(raw_val, bool)
                else ("必须是布尔值" if loc == "zh" else "Must be a boolean")
            )
        elif spec.type == "string":
            err = _check_string(spec, raw_val, loc)
        else:
            err = _check_array(spec, raw_val, loc)

        if err is not None:
            errors[spec.name] = err
        else:
            plain_values[spec.name] = raw_val

    if errors:
        raise PluginSettingsValidationError(errors)

    return ValidatedPluginSettings(
        plain_values=plain_values,
        secret_updates=secret_updates,
        configured_secrets=tuple(sorted(configured_secrets)),
    )


def render_plugin_settings(
    plugin_id: str,
    schema: PluginSettingsSchema,
    *,
    plain_values: Mapping[str, Any],
    configured_secrets: frozenset[str],
    locale: str = "zh",
) -> dict[str, Any]:
    """渲染符合 ``spec/forms/plugin_settings.v1.schema.json`` 的表单字典（永不回显密钥）。"""
    loc = _locale_key(locale)
    rendered_fields: list[dict[str, Any]] = []
    for spec in schema.fields:
        is_configured = spec.name in configured_secrets if spec.secret else spec.name in plain_values
        current_val = None if spec.secret else plain_values.get(spec.name, spec.default)
        rendered_fields.append(
            {
                "name": spec.name,
                "type": spec.type,
                "label": spec.label[loc],
                "description": spec.description[loc],
                "group": spec.group,
                "env": spec.env,
                "required": spec.required,
                "secret": spec.secret,
                "configured": is_configured,
                "default": spec.default,
                "value": current_val,
                "format": spec.format,
                "pattern": spec.pattern,
                "pattern_message": (
                    spec.pattern_message[loc] if spec.pattern_message is not None else None
                ),
                "minimum": spec.minimum,
                "maximum": spec.maximum,
                "multiple_of": spec.multiple_of,
                "min_length": spec.min_length,
                "max_length": spec.max_length,
                "enum": list(spec.enum),
                "min_items": spec.min_items,
                "max_items": spec.max_items,
                "unique_items": spec.unique_items,
            }
        )
    return {
        "plugin_id": plugin_id,
        "title": schema.title,
        "description": schema.description,
        "fields": rendered_fields,
    }


def build_plugin_env(
    schema: PluginSettingsSchema,
    *,
    plain_values: Mapping[str, Any],
    secret_values: Mapping[str, str],
) -> dict[str, str]:
    """将已保存的普通配置与现解的密钥拼成插件沙盒环境变量字典（全字符串值）。"""
    env: dict[str, str] = {}
    for spec in schema.fields:
        if spec.secret:
            secret_val = secret_values.get(spec.name)
            if secret_val is not None:
                env[spec.env] = secret_val
            continue
        val = plain_values.get(spec.name, spec.default)
        if val is None:
            continue
        if isinstance(val, bool):
            env[spec.env] = "true" if val else "false"
        elif isinstance(val, list):
            env[spec.env] = ",".join(str(x) for x in val)
        else:
            env[spec.env] = str(val)
    return env
