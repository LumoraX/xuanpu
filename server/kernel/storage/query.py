"""文档查询的共用部分：校验 ``where`` 与 ``order_by``、编解码翻页游标。

三份存储实现共用这里的校验，保证同一个查询在内存、SQLite、Postgres 上要么都合法、要么都抛
``ValueError``；游标的格式也一致（对调用方不透明）。字段名只允许标识符形状，SQL 实现可以放心
拼进 JSON 路径。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

Operator = Literal["$eq", "$in", "$lt", "$lte", "$gt", "$gte"]

RANGE_OPERATORS: frozenset[str] = frozenset({"$lt", "$lte", "$gt", "$gte"})
WHERE_OPERATORS: frozenset[str] = RANGE_OPERATORS | {"$in"}
FIELD_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SCALARS = (str, int, float, bool)


@dataclass(frozen=True)
class Condition:
    """一条查询条件：字段、操作符、比较值。``field == "id"`` 指文档 id。"""

    field: str
    op: Operator
    value: Any


@dataclass(frozen=True)
class OrderBy:
    """排序：字段（None 表示只按 id）与是否倒序。"""

    field: str | None
    descending: bool

    @property
    def raw(self) -> str | None:
        """还原成调用方给的 ``order_by`` 字符串。"""
        if self.field is None:
            return None
        return f"-{self.field}" if self.descending else self.field


@dataclass(frozen=True)
class Cursor:
    """翻页游标的内容：上一页最后一条的排序值（None 表示缺失或 null）与 id。"""

    value: Any
    id: str


def check_field(field: str) -> str:
    """字段名只能是顶层标识符；不合就抛 ``ValueError``。"""
    if not FIELD_PATTERN.fullmatch(field):
        raise ValueError(f"查询字段 {field!r} 不合规：只支持顶层字段名")
    return field


def _check_scalar(field: str, op: str, value: Any) -> None:
    """比较值必须是字符串、数字或布尔。"""
    if not isinstance(value, _SCALARS):
        raise ValueError(f"字段 {field!r} 的 {op} 比较值必须是字符串、数字或布尔，收到 {value!r}")


def _parse_operators(field: str, spec: Mapping[str, Any]) -> list[Condition]:
    """把 ``{"$lt": 3, "$in": [...]}`` 这样的操作符字典拆成条件。"""
    if not spec:
        raise ValueError(f"字段 {field!r} 的操作符字典是空的")
    conditions: list[Condition] = []
    for op, value in spec.items():
        if op not in WHERE_OPERATORS:
            raise ValueError(f"不支持的查询操作符 {op!r}；只支持 {sorted(WHERE_OPERATORS)}")
        if op == "$in":
            if not isinstance(value, list | tuple):
                raise ValueError(f"字段 {field!r} 的 $in 需要列表，收到 {value!r}")
            for item in value:
                _check_scalar(field, op, item)
            conditions.append(Condition(field, "$in", list(value)))
        else:
            _check_scalar(field, op, value)
            conditions.append(Condition(field, op, value))  # type: ignore[arg-type]
    return conditions


def parse_where(where: Mapping[str, Any] | None) -> list[Condition]:
    """校验并拆开 ``where``；规范以外的写法抛 ``ValueError``。

    支持顶层字段相等（值为标量或 None，None 匹配缺失或 null）与 ``$in``、``$lt``、``$lte``、
    ``$gt``、``$gte``。
    """
    conditions: list[Condition] = []
    for field, spec in (where or {}).items():
        check_field(field)
        if isinstance(spec, dict):
            conditions += _parse_operators(field, spec)
            continue
        if spec is not None:
            _check_scalar(field, "相等", spec)
        conditions.append(Condition(field, "$eq", spec))
    return conditions


def parse_order_by(order_by: str | None) -> OrderBy:
    """解析 ``order_by``：顶层字段名，前面加 "-" 表示倒序。"""
    if order_by is None:
        return OrderBy(None, False)
    descending = order_by.startswith("-")
    field = check_field(order_by[1:] if descending else order_by)
    return OrderBy(field, descending)


JsonKind = Literal["null", "boolean", "number", "string", "array", "object"]


def json_kind(value: Any) -> JsonKind:
    """值的 JSON 类型；布尔不算数字。比较与排序都只在同一种 JSON 类型之间进行。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list | tuple):
        return "array"
    return "object"


def check_sort_kinds(field: str, values: Iterable[Any]) -> None:
    """排序字段的值（不算缺失与 null）必须是同一种 JSON 标量，否则抛 ``ValueError``。"""
    kinds = {json_kind(v) for v in values} - {"null"}
    if len(kinds) > 1 or kinds & {"array", "object"}:
        raise ValueError(f"排序字段 {field!r} 的值类型不一致或不是标量：{sorted(kinds)}")


def check_limit(limit: int) -> None:
    """``limit`` 至少为 1。"""
    if limit < 1:
        raise ValueError(f"limit 至少为 1，收到 {limit}")


def encode_cursor(order: OrderBy, value: Any, id: str) -> str:
    """把上一页最后一条编码成不透明游标；游标里带着排序方式，换了排序就不能再用。"""
    raw = json.dumps({"o": order.raw, "v": value, "i": id}, ensure_ascii=False,
                     separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def decode_cursor(order: OrderBy, after: str) -> Cursor:
    """解开游标；游标坏了或与本次排序不符抛 ``ValueError``。"""
    try:
        data = json.loads(base64.urlsafe_b64decode(after.encode("ascii")).decode("utf-8"))
    except (binascii.Error, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"翻页游标无效：{after!r}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("i"), str) or "v" not in data:
        raise ValueError(f"翻页游标无效：{after!r}")
    if data.get("o") != order.raw:
        raise ValueError("翻页游标与本次的 order_by 不符")
    return Cursor(data["v"], data["i"])
