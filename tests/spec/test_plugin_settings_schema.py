"""插件 Settings 表单 JSON 契约（``spec/forms/plugin_settings.v1.schema.json``）测试。"""

from __future__ import annotations

import json
from importlib.resources import files
from typing import Any

import jsonschema
import pytest


def _schema() -> dict[str, Any]:
    """读取 plugin_settings.v1.schema.json。"""
    text = (files("spec") / "forms" / "plugin_settings.v1.schema.json").read_text(encoding="utf-8")
    loaded: dict[str, Any] = json.loads(text)
    return loaded


def _sample_field(**overrides: Any) -> dict[str, Any]:
    """构造一个合法的渲染字段对象。"""
    base: dict[str, Any] = {
        "name": "min_quiet_seconds",
        "type": "integer",
        "label": "编辑冷静期（秒）",
        "description": "文档停笔满该时长才触发同步",
        "group": "sync",
        "env": "AFFINE_MIN_QUIET_SECONDS",
        "required": False,
        "secret": False,
        "configured": True,
        "default": 300,
        "value": 300,
        "format": None,
        "pattern": None,
        "pattern_message": None,
        "minimum": 0,
        "maximum": 86400,
        "multiple_of": None,
        "min_length": None,
        "max_length": None,
        "enum": [],
        "min_items": None,
        "max_items": None,
        "unique_items": False,
    }
    base.update(overrides)
    return base


def _sample_form(**overrides: Any) -> dict[str, Any]:
    """构造一份合法的插件 Settings 表单。"""
    base: dict[str, Any] = {
        "plugin_id": "affine-sync",
        "title": "AFFiNE 同步插件设置",
        "description": "配置 AFFiNE 连接与同步冷静期",
        "fields": [_sample_field()],
    }
    base.update(overrides)
    return base


def test_plugin_settings_schema_is_valid_draft_2020_12() -> None:
    """schema 本身须合 JSON Schema Draft 2020-12。"""
    schema = _schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    jsonschema.Draft202012Validator.check_schema(schema)


def test_plugin_settings_schema_accepts_valid_form() -> None:
    """合法表单（含 email/uri/integer/secret 等字段）通过校验。"""
    form = _sample_form(
        fields=[
            _sample_field(),
            _sample_field(
                name="contact_email",
                type="string",
                format="email",
                env="CONTACT_EMAIL",
                value="ops@example.com",
                default=None,
                minimum=None,
                maximum=None,
            ),
            _sample_field(
                name="affine_token",
                type="string",
                secret=True,
                configured=True,
                env="AFFINE_TOKEN",
                value=None,
                default=None,
                minimum=None,
                maximum=None,
            ),
        ]
    )
    jsonschema.validate(form, _schema())


@pytest.mark.parametrize(
    "bad",
    [
        _sample_form(extra_key=1),
        _sample_form(plugin_id="Bad_Plugin"),
        _sample_form(fields=[_sample_field(type="float")]),
        _sample_form(fields=[_sample_field(format="phone")]),
        _sample_form(fields=[_sample_field(env="lowercase_env")]),
    ],
)
def test_plugin_settings_schema_rejects_invalid_shapes(bad: dict[str, Any]) -> None:
    """未知字段、非法 plugin_id、未知类型/format/env 均被 schema 拒绝。"""
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, _schema())
