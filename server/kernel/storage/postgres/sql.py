"""把文档查询翻成 Postgres 的 SQL：按 JSON 类型比较，不按文本比较（约定 3–7）。

``body`` 是 jsonb，字段取值是 ``body->'f'``；字段名已由 ``parse_where`` / ``parse_order_by``
限定为标识符形状，这里再校验一次后直接拼进字面量。比较值一律走参数（``$n``）。

- null 等同缺失：``NULLIF(body->'f', 'null'::jsonb)``，缺失与 JSON null 都成 SQL NULL（约定 4）。
- 相等：jsonb 的 ``=`` 本身区分 JSON 类型（``true`` 不等于 ``1``，``"2"`` 不等于 ``2``，
  ``1`` 等于 ``1.0``），比较值序列化成 JSON 文本当 jsonb 参数传入（约定 5）。
- 大小：jsonb 跨类型也能比大小（按类型排位），所以先用 ``jsonb_typeof`` 限定同一种类型。数字与布尔
  按 jsonb 比；字符串取出文本按 ``COLLATE "C"`` 比——jsonb 里的字符串按库的默认排序规则比较
  （如 en_US 下 ``"a" < "B"``），与内存、SQLite 的按码位比较不一致；UTF-8 下 "C" 就是码位序。
- 排序：排序字段的值（不算缺失与 null）都是字符串时按文本 ``COLLATE "C"`` 排，否则按 jsonb 排；
  缺失与 null 最大，同值按 id 正序（约定 6）。``collection``、``id`` 列在迁移里就是
  ``COLLATE "C"``。

Postgres 的 jsonb 与 text 存不了 NUL 字符：含 NUL 的参数在发给库之前就抛 ``ValueError``，
免得语句失败把整个事务标成中止。
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from server.kernel.storage.query import check_field, check_sort_kinds, json_kind

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.kernel.storage.query import Condition, Cursor, OrderBy

_SQL_OPS = {"$lt": "<", "$lte": "<=", "$gt": ">", "$gte": ">="}
_FALSE = "FALSE"
_NUL_ESCAPE = re.compile(r"(?<!\\)(?:\\\\)*\\u0000")
"""JSON 文本里的 ``\\u0000`` 转义（前面的反斜杠成对时才是转义，不是字面的 ``\\u0000``）。"""

TYPEOF_SAMPLES: dict[str, Any] = {
    "string": "", "number": 0, "boolean": False, "array": [], "object": {},
}
"""``jsonb_typeof`` 的结果对应的代表值，用来复用 ``check_sort_kinds``（``null`` 不算）。"""


def dump_json(value: Any) -> str:
    """序列化成 JSON 文本；NaN / Infinity、不可序列化的内容与 NUL 字符在这里就报错。"""
    text = json.dumps(value, ensure_ascii=False, allow_nan=False)
    if _NUL_ESCAPE.search(text):
        raise ValueError("Postgres 存不了含 NUL（\\u0000）的字符串")
    return text


def check_params(params: Iterable[Any]) -> None:
    """语句参数里的字符串不能含 NUL（Postgres 的 text 存不了）；含就抛 ``ValueError``。"""
    for value in params:
        if isinstance(value, str) and "\x00" in value:
            raise ValueError("Postgres 存不了含 NUL 的字符串")
        if isinstance(value, list | tuple):
            check_params(value)


class Params:
    """按出现顺序给语句参数编号：``add`` 返回占位符 ``$n``，``values`` 是按序的参数表。"""

    def __init__(self, initial: Iterable[Any] = ()) -> None:
        """可带上已占好位置的参数（如主人、集合）。"""
        self.values: list[Any] = list(initial)

    def add(self, value: Any) -> str:
        """登记一个参数，返回它的占位符。"""
        self.values.append(value)
        return f"${len(self.values)}"


def _json_field(field: str) -> str:
    """字段的 jsonb 取值（缺失时为 SQL NULL，JSON null 仍是 jsonb 的 null）。"""
    return f"(body->'{check_field(field)}')"


def value_expr(field: str) -> str:
    """字段取值；``id`` 是文档 id 列，其余字段缺失或为 JSON null 时都是 SQL NULL。"""
    if field == "id":
        return "id"
    return f"NULLIF(body->'{check_field(field)}', 'null'::jsonb)"


def type_expr(field: str) -> str:
    """字段的 JSON 类型；缺失时为 SQL NULL，JSON null 时为 ``'null'``。"""
    return f"jsonb_typeof(body->'{check_field(field)}')"


def text_expr(field: str) -> str:
    """字符串字段的文本，按码位比较；JSON null 与缺失都是 SQL NULL。"""
    return f"((body->>'{check_field(field)}') COLLATE \"C\")"


def _range(field: str, op: str, value: Any, params: Params) -> str:
    """大小比较：只在同一种 JSON 类型之间进行。"""
    if field == "id":
        return f"id {op} {params.add(value)}" if isinstance(value, str) else _FALSE
    kind = json_kind(value)
    if kind == "string":
        return f"({type_expr(field)} = 'string' AND {text_expr(field)} {op} {params.add(value)})"
    placeholder = params.add(dump_json(value))
    return f"({type_expr(field)} = '{kind}' AND {_json_field(field)} {op} {placeholder}::jsonb)"


def _equals(field: str, value: Any, params: Params) -> str:
    """相等：jsonb 的 ``=`` 区分 JSON 类型；``id`` 只和字符串相等。"""
    if field == "id":
        return f"id = {params.add(value)}" if isinstance(value, str) else _FALSE
    return f"({_json_field(field)} = {params.add(dump_json(value))}::jsonb)"


def condition_sql(cond: Condition, params: Params) -> str:
    """一条条件翻成 SQL 片段，参数登记进 ``params``。"""
    if cond.op == "$eq" and cond.value is None:
        return _FALSE if cond.field == "id" else f"({value_expr(cond.field)} IS NULL)"
    if cond.op == "$eq":
        return _equals(cond.field, cond.value, params)
    if cond.op == "$in":
        parts = [_equals(cond.field, item, params) for item in cond.value]
        return "(" + " OR ".join(parts) + ")" if parts else _FALSE
    return _range(cond.field, _SQL_OPS[cond.op], cond.value, params)


def sort_kind(field: str, typeofs: Iterable[str | None], cursor: Cursor | None) -> str | None:
    """排序字段（不算缺失与 null）的 JSON 类型；不是同一种标量抛 ``ValueError``。

    ``typeofs`` 是满足 where 的全部行的 ``jsonb_typeof``（去重）；游标里的值也算一个。
    都缺失或为 null 时返回 None。
    """
    samples = [TYPEOF_SAMPLES[t] for t in typeofs if t in TYPEOF_SAMPLES]
    if cursor is not None:
        samples.append(cursor.value)
    check_sort_kinds(field, samples)
    kinds = {json_kind(v) for v in samples} - {"null"}
    return kinds.pop() if kinds else None


def sort_expr(field: str, kind: str | None) -> str:
    """排序用的表达式：``id`` 列；字符串按码位的文本；其余按 jsonb（null 已成 SQL NULL）。"""
    if field == "id":
        return "id"
    return text_expr(field) if kind == "string" else value_expr(field)


def order_sql(order: OrderBy, kind: str | None) -> str:
    """ORDER BY：缺失与 null 最大；倒序时同值仍按 id 正序。"""
    if order.field is None:
        return "id"
    v = sort_expr(order.field, kind)
    if order.descending:
        return f"({v} IS NULL) DESC, {v} DESC, id"
    return f"({v} IS NULL), {v}, id"


def _sort_param(field: str, kind: str | None, value: Any, params: Params) -> str:
    """游标排序值的占位符：与 ``sort_expr`` 同一种比较（文本或 jsonb）。"""
    if field == "id":
        if not isinstance(value, str):
            raise ValueError("翻页游标无效：按 id 排序的游标值必须是字符串")
        return params.add(value)
    if kind == "string":
        return params.add(value)
    return params.add(dump_json(value)) + "::jsonb"


def cursor_sql(order: OrderBy, cursor: Cursor, kind: str | None, params: Params) -> str:
    """翻页游标之后的行：缺失与 null 视为最大（正序在最后，倒序在最前），同值按 id 正序。"""
    if order.field is None:
        return f"id > {params.add(cursor.id)}"
    v = sort_expr(order.field, kind)
    if cursor.value is None:
        after_id = f"id > {params.add(cursor.id)}"
        if order.descending:
            return f"(({v} IS NULL AND {after_id}) OR {v} IS NOT NULL)"
        return f"({v} IS NULL AND {after_id})"
    x = _sort_param(order.field, kind, cursor.value, params)
    after_id = f"id > {params.add(cursor.id)}"
    op = "<" if order.descending else ">"
    nulls = "" if order.descending else f" OR {v} IS NULL"
    return f"(({v} IS NOT NULL AND ({v} {op} {x} OR ({v} = {x} AND {after_id}))){nulls})"


def like_pattern(term: str) -> str:
    """把词转成 ``ILIKE '%词%' ESCAPE '\\'`` 的模式，词里的 ``%``、``_``、``\\`` 按字面。"""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
