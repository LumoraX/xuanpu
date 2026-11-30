"""体验投影三份 JSON Schema（``spec/experience/v1/``）的测试。"""

from __future__ import annotations

import copy
import json
from importlib.resources import files
from typing import Any

import jsonschema
import pytest

from tests.fakes import experience_samples as s

NAMES = {
    "stage-event": (s.STAGE_EVENT_VALID, s.STAGE_EVENT_INVALID),
    "overview": (s.OVERVIEW_VALID, s.OVERVIEW_INVALID),
    "conversation-message": (s.CONVERSATION_MESSAGE_VALID, s.CONVERSATION_MESSAGE_INVALID),
}


def _validator(name: str) -> jsonschema.Draft202012Validator:
    """读出一份 schema 并建校验器。"""
    path = files("spec") / "experience" / "v1" / f"{name}.schema.json"
    return jsonschema.Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("name", NAMES)
def test_schema_itself_valid(name: str) -> None:
    """schema 本身是合法的 draft 2020-12。"""
    jsonschema.Draft202012Validator.check_schema(_validator(name).schema)


@pytest.mark.parametrize("name", NAMES)
def test_samples(name: str) -> None:
    """合法样本通过，非法样本不通过。"""
    valid, invalid = NAMES[name]
    v = _validator(name)
    for sample in valid:
        v.validate(sample)
    for sample in invalid:
        assert not v.is_valid(sample)


def test_stage_event_requires_event_ref() -> None:
    """缺 event_ref 或为空串都不通过。"""
    v = _validator("stage-event")
    ev = copy.deepcopy(s.STAGE_EVENT_VALID[0])
    ev["event_ref"] = ""
    assert not v.is_valid(ev)
    del ev["event_ref"]
    assert not v.is_valid(ev)


def test_message_role_only_owner_or_butler() -> None:
    """role 只能是 owner / butler。"""
    v = _validator("conversation-message")
    m: dict[str, Any] = copy.deepcopy(s.CONVERSATION_MESSAGE_VALID[0])
    m["role"] = "system"
    assert not v.is_valid(m)


@pytest.mark.parametrize("block", ["today", "waiting", "in_progress", "notifications"])
def test_overview_requires_each_block(block: str) -> None:
    """概览缺四块中任一块都不通过。"""
    o = copy.deepcopy(s.OVERVIEW_VALID[0])
    del o[block]
    assert not _validator("overview").is_valid(o)


def test_overview_unavailable_allowed() -> None:
    """带 unavailable 的通过。"""
    _validator("overview").validate(s.OVERVIEW_VALID[1])


def test_extra_fields_rejected() -> None:
    """多余字段一律不收。"""
    for name, (valid, _) in NAMES.items():
        o = copy.deepcopy(valid[0])
        o["extra"] = 1
        assert not _validator(name).is_valid(o)


def test_spec_experience_is_json_only() -> None:
    """红线 9：spec/experience 只有 JSON。"""
    d = files("spec") / "experience" / "v1"
    assert sorted(p.name for p in d.iterdir()) == sorted(f"{n}.schema.json" for n in NAMES)
