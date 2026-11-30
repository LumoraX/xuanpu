"""把查询条件翻成 SQLite 的 SQL：按 JSON 类型比较，不按文本。

``json_extract`` 把 JSON ``true`` 返回成 1，所以每条条件都先用 ``json_type`` 限定类型
（约定 4、5）：字段缺失或为 null 时不满足任何条件（``{"f": None}`` 除外）；布尔不是数字；
字符串不和数字比。字段名已由 ``parse_where`` 限定为标识符形状，可以直接拼进 JSON 路径。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from server.kernel.storage.query import Condition

_SQL_OPS = {"$lt": "<", "$lte": "<=", "$gt": ">", "$gte": ">="}
_FALSE: tuple[str, list[Any]] = ("0", [])


def value_expr(field: str) -> str:
    """字段取值的 SQL 表达式；``id`` 是文档 id 列，其余取 ``body`` 顶层字段。"""
    return "id" if field == "id" else f"json_extract(body, '$.{field}')"


def type_expr(field: str) -> str:
    """字段 JSON 类型的 SQL 表达式；缺失时为 SQL NULL。"""
    return f"json_type(body, '$.{field}')"


def _scalar(field: str, op: str, value: Any) -> tuple[str, list[Any]]:
    """一个标量与字段按给定比较符比较，限定同一 JSON 类型。"""
    if field == "id":
        if not isinstance(value, str):
            return _FALSE
        return f"id {op} ?", [value]
    jtype = type_expr(field)
    if isinstance(value, bool):
        # 布尔：true / false 各是一种 json_type，按 0 / 1 比大小
        return f"({jtype} IN ('true', 'false') AND ({jtype} = 'true') {op} ?)", [int(value)]
    if isinstance(value, str):
        return f"({jtype} = 'text' AND {value_expr(field)} {op} ?)", [value]
    return f"({jtype} IN ('integer', 'real') AND {value_expr(field)} {op} ?)", [value]


def _equals(field: str, value: Any) -> tuple[str, list[Any]]:
    """相等条件；布尔的相等直接看 json_type，免得 true 与 1 混淆。"""
    if isinstance(value, bool) and field != "id":
        return f"({type_expr(field)} = ?)", ["true" if value else "false"]
    return _scalar(field, "=", value)


def condition_sql(cond: Condition) -> tuple[str, list[Any]]:
    """一条条件翻成 SQL 片段与参数。"""
    if cond.op == "$eq" and cond.value is None:
        if cond.field == "id":
            return _FALSE
        jtype = type_expr(cond.field)
        return f"({jtype} IS NULL OR {jtype} = 'null')", []
    if cond.op == "$eq":
        return _equals(cond.field, cond.value)
    if cond.op == "$in":
        parts = [_equals(cond.field, item) for item in cond.value]
        if not parts:
            return _FALSE
        return "(" + " OR ".join(p[0] for p in parts) + ")", [x for p in parts for x in p[1]]
    return _scalar(cond.field, _SQL_OPS[cond.op], cond.value)
