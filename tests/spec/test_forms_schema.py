"""表单 JSON 形状（``spec/forms/v1.schema.json``）本身的测试。

这份 schema 是 Web 端渲染「更多」的唯一依据，属于对外规范：它必须是合法的 draft 2020-12，
只认第 6 节的十栏与十一种控件，多一个字段都不收。
"""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

import jsonschema
import pytest

KINDS = ["text", "textarea", "number", "bool", "date", "datetime",
         "select", "multiselect", "file", "secret", "ref"]
SECTIONS = ["files", "matters", "todos", "calendar", "reminders",
            "people", "connections", "grants", "records", "settings"]


def _schema() -> dict[str, Any]:
    """读出规范里的表单 schema。"""
    text = (files("spec") / "forms" / "v1.schema.json").read_text(encoding="utf-8")
    loaded: dict[str, Any] = json.loads(text)
    return loaded


def _form(**changes: Any) -> dict[str, Any]:
    """一份合法的表单，可覆盖顶层字段。"""
    form: dict[str, Any] = {
        "command": "agenda.create_todo",
        "title": "Create todo",
        "section": "todos",
        "list_query": None,
        "fields": [
            {"name": "title", "kind": "text", "label": "Title", "required": True,
             "options": [], "ref": None},
        ],
    }
    form.update(changes)
    return form


def test_schema_is_valid_draft_2020_12() -> None:
    """schema 自身合 draft 2020-12 元模式。"""
    schema = _schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    jsonschema.Draft202012Validator.check_schema(schema)


def test_schema_accepts_valid_form() -> None:
    """合法表单通过。"""
    jsonschema.validate(_form(), _schema())


def test_schema_lists_exact_kinds_and_sections() -> None:
    """控件与栏目的枚举与规范第 6 节逐字一致。"""
    schema = _schema()
    assert schema["properties"]["section"]["enum"] == SECTIONS
    assert schema["$defs"]["field"]["properties"]["kind"]["enum"] == KINDS


@pytest.mark.parametrize("bad", [
    _form(extra=1),
    _form(section="bogus"),
    _form(fields=[{"name": "x", "kind": "slider", "label": "X", "required": True,
                   "options": [], "ref": None}]),
    _form(fields=[{"name": "x", "kind": "text", "label": "X", "required": True,
                   "options": [], "ref": None, "default": "y"}]),
    {k: v for k, v in _form().items() if k != "fields"},
])
def test_schema_rejects_bad_forms(bad: dict[str, Any]) -> None:
    """多余字段、未知栏目、未知控件、缺字段都不收。"""
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, _schema())
