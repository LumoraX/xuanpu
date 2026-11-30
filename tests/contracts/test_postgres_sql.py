"""Postgres 实现里拼 SQL 的纯函数：不连库，逐条核对生成的 SQL 片段与参数。"""

from __future__ import annotations

from string import Template
from typing import Any

import pytest
from taifeng_stores import SqlNamespace

from server.kernel.storage.migrations.runner import load_set
from server.kernel.storage.postgres.sql import (
    Params,
    check_params,
    condition_sql,
    cursor_sql,
    dump_json,
    like_pattern,
    order_sql,
    sort_kind,
)
from server.kernel.storage.query import Condition, Cursor, OrderBy, parse_where


def _sql(where: dict[str, Any]) -> tuple[list[str], list[Any]]:
    """把 where 翻成 SQL 片段，前两个参数位留给主人与集合。"""
    params = Params(["own_a", "c"])
    return [condition_sql(c, params) for c in parse_where(where)], params.values[2:]


def test_params_number_in_order() -> None:
    """占位符按登记顺序从已有参数之后接着编号。"""
    params = Params(["o", "c"])
    assert (params.add(1), params.add("x")) == ("$3", "$4")
    assert params.values == ["o", "c", 1, "x"]


def test_equality_compares_as_jsonb() -> None:
    """相等走 jsonb 的 ``=``（区分 JSON 类型），值序列化成 JSON 文本当参数。"""
    assert _sql({"v": True}) == (["((body->'v') = $3::jsonb)"], ["true"])
    assert _sql({"v": 1}) == (["((body->'v') = $3::jsonb)"], ["1"])
    assert _sql({"v": "2"}) == (["((body->'v') = $3::jsonb)"], ['"2"'])
    assert _sql({"v": "王总"}) == (["((body->'v') = $3::jsonb)"], ['"王总"'])


def test_null_matches_missing_or_null() -> None:
    """``{"f": None}`` 用 NULLIF 把 JSON null 当 SQL NULL；id 永远不为 null。"""
    assert _sql({"v": None}) == (["(NULLIF(body->'v', 'null'::jsonb) IS NULL)"], [])
    assert _sql({"id": None}) == (["FALSE"], [])


def test_in_is_or_of_equalities() -> None:
    """``$in`` 是逐项相等的 OR；空列表恒假。"""
    assert _sql({"s": {"$in": ["open", 1]}}) == (
        ["(((body->'s') = $3::jsonb) OR ((body->'s') = $4::jsonb))"], ['"open"', "1"])
    assert _sql({"s": {"$in": []}}) == (["FALSE"], [])


def test_range_is_guarded_by_json_type() -> None:
    """大小比较先限定同一种 JSON 类型；字符串按码位比较文本。"""
    assert _sql({"v": {"$gt": 1}}) == (
        ["(jsonb_typeof(body->'v') = 'number' AND (body->'v') > $3::jsonb)"], ["1"])
    assert _sql({"v": {"$lte": False}}) == (
        ["(jsonb_typeof(body->'v') = 'boolean' AND (body->'v') <= $3::jsonb)"], ["false"])
    assert _sql({"v": {"$lt": "b"}}) == (
        ["(jsonb_typeof(body->'v') = 'string' AND ((body->>'v') COLLATE \"C\") < $3)"], ["b"])


def test_id_conditions_use_the_id_column() -> None:
    """``id`` 是文档 id 列，只和字符串比较；非字符串恒假。"""
    assert _sql({"id": "t1"}) == (["id = $3"], ["t1"])
    assert _sql({"id": 1}) == (["FALSE"], [])
    assert _sql({"id": {"$gte": "t2"}}) == (["id >= $3"], ["t2"])
    assert _sql({"id": {"$gt": 2}}) == (["FALSE"], [])


def test_field_name_is_validated_again() -> None:
    """拼进 SQL 的字段名再校验一次：不是标识符形状就抛 ValueError。"""
    with pytest.raises(ValueError):
        condition_sql(Condition("a'b", "$eq", 1), Params())


def test_nan_comparison_value_is_rejected() -> None:
    """比较值是 NaN 时序列化就报错，不发给库。"""
    with pytest.raises(ValueError):
        _sql({"v": {"$gt": float("nan")}})


def test_sort_kind_from_typeofs_and_cursor() -> None:
    """排序类型取自全部行的 jsonb_typeof（不算 null 与缺失）加游标值；混了就抛 ValueError。"""
    assert sort_kind("v", ["number", "null", None], None) == "number"
    assert sort_kind("v", [None, "null"], None) is None
    assert sort_kind("v", [], Cursor("x", "d1")) == "string"
    assert sort_kind("v", ["boolean"], Cursor(None, "d1")) == "boolean"
    for typeofs, cursor in [(["number", "string"], None), (["boolean", "number"], None),
                            (["array"], None), (["number"], Cursor("x", "d1"))]:
        with pytest.raises(ValueError):
            sort_kind("v", typeofs, cursor)


def test_order_sql_puts_nulls_last_ascending_and_first_descending() -> None:
    """缺失与 null 最大；倒序时同值仍按 id 正序；字符串按码位的文本排。"""
    v = "NULLIF(body->'v', 'null'::jsonb)"
    assert order_sql(OrderBy(None, False), None) == "id"
    assert order_sql(OrderBy("v", False), "number") == f"({v} IS NULL), {v}, id"
    assert order_sql(OrderBy("v", True), None) == f"({v} IS NULL) DESC, {v} DESC, id"
    t = "((body->>'v') COLLATE \"C\")"
    assert order_sql(OrderBy("v", False), "string") == f"({t} IS NULL), {t}, id"
    assert order_sql(OrderBy("id", True), None) == "(id IS NULL) DESC, id DESC, id"


def test_cursor_sql_without_sort_field() -> None:
    """只按 id 翻页：id 大于游标 id。"""
    params = Params(["o", "c"])
    assert cursor_sql(OrderBy(None, False), Cursor(None, "d2"), None, params) == "id > $3"
    assert params.values[2:] == ["d2"]


def test_cursor_sql_with_value() -> None:
    """有排序值的游标：正序时更大的值、同值更大的 id、再加缺失与 null；倒序时更小的值。"""
    v = "NULLIF(body->'v', 'null'::jsonb)"
    params = Params(["o", "c"])
    sql = cursor_sql(OrderBy("v", False), Cursor(2, "d1"), "number", params)
    assert sql == (f"(({v} IS NOT NULL AND ({v} > $3::jsonb OR ({v} = $3::jsonb AND id > $4)))"
                   f" OR {v} IS NULL)")
    assert params.values[2:] == ["2", "d1"]
    params = Params(["o", "c"])
    sql = cursor_sql(OrderBy("v", True), Cursor("b", "d1"), "string", params)
    t = "((body->>'v') COLLATE \"C\")"
    assert sql == f"(({t} IS NOT NULL AND ({t} < $3 OR ({t} = $3 AND id > $4))))"
    assert params.values[2:] == ["b", "d1"]


def test_cursor_sql_with_null_value() -> None:
    """游标停在缺失或 null 上：正序只剩 null 里 id 更大的；倒序还要加上全部非 null 的。"""
    v = "NULLIF(body->'v', 'null'::jsonb)"
    params = Params(["o", "c"])
    assert cursor_sql(OrderBy("v", False), Cursor(None, "d1"), None, params) == (
        f"({v} IS NULL AND id > $3)")
    params = Params(["o", "c"])
    assert cursor_sql(OrderBy("v", True), Cursor(None, "d1"), None, params) == (
        f"(({v} IS NULL AND id > $3) OR {v} IS NOT NULL)")


def test_cursor_sql_by_id_requires_string_value() -> None:
    """按 id 排序的游标值必须是字符串（伪造的游标抛 ValueError，不发给库）。"""
    params = Params(["o", "c"])
    assert cursor_sql(OrderBy("id", False), Cursor("d1", "d1"), None, params) == (
        "((id IS NOT NULL AND (id > $3 OR (id = $3 AND id > $4))) OR id IS NULL)")
    with pytest.raises(ValueError):
        cursor_sql(OrderBy("id", False), Cursor(5, "d1"), None, Params())


def test_like_pattern_escapes_wildcards() -> None:
    """``%``、``_``、``\\`` 按字面。"""
    assert like_pattern("5%") == "%5\\%%"
    assert like_pattern("a_") == "%a\\_%"
    assert like_pattern("a\\b") == "%a\\\\b%"
    assert like_pattern("老张") == "%老张%"


def test_dump_json_rejects_nul_and_nan_only() -> None:
    """NUL 字符与 NaN 报错；字面的反斜杠加 ``u0000`` 不是 NUL，照常序列化。"""
    with pytest.raises(ValueError):
        dump_json({"v": "a\x00b"})
    with pytest.raises(ValueError):
        dump_json({"v": "\\\x00"})
    with pytest.raises(ValueError):
        dump_json({"v": float("inf")})
    assert dump_json({"v": "a\\u0000b"}) == '{"v": "a\\\\u0000b"}'
    assert dump_json({"v": "中"}) == '{"v": "中"}'


def test_check_params_rejects_nul_in_text_and_nested_rows() -> None:
    """语句参数里（含 executemany 的行）的字符串不能有 NUL。"""
    check_params(["a", 1, None, ("b", 2)])
    with pytest.raises(ValueError):
        check_params(["a\x00"])
    with pytest.raises(ValueError):
        check_params([[("ok", "bad\x00")]])


def test_migration_substitutes_and_enables_rls_on_every_table() -> None:
    """``core`` 的 Postgres 脚本能代入命名空间；五张表都开并 FORCE 行级安全、各有一条按主人的策略。"""
    [migration] = load_set("core", "postgres")
    sql = Template(migration.sql_template).substitute(schema="s1", prefix="xp_")
    assert "$" not in sql
    for table in ["documents", "events", "event_seq", "text_docs", "blobs"]:
        name = f'"s1"."xp_{table}"'
        assert f"CREATE TABLE {name}" in sql
        assert f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;" in sql
        assert f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;" in sql
        assert f'CREATE POLICY "xp_{table}_owner" ON {name}' in sql
    assert sql.count("current_setting('xp.owner_id', true)") == 10
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm;" in sql
    assert "SECURITY DEFINER" in sql
    assert 'REVOKE ALL ON FUNCTION "s1"."xp_owner_ids"() FROM PUBLIC;' in sql
    SqlNamespace(schema="s1", prefix="xp_").table("owner_ids")  # 名字在命名空间规则之内
