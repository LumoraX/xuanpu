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
    return jsonschema.Draft202012Validator(
        json.loads(path.read_text(encoding="utf-8")),
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    )


@pytest.mark.parametrize("name", NAMES)
def test_schema_itself_valid(name: str) -> None:
    """schema 本身是合法的 draft 2020-12。"""
    jsonschema.Draft202012Validator.check_schema(_validator(name).schema)


_VALID = [pytest.param(n, x, id=f"{n}-valid-{i}") for n, (vs, _) in NAMES.items()
          for i, x in enumerate(vs)]
_INVALID = [pytest.param(n, x, id=f"{n}-invalid-{i}") for n, (_, vs) in NAMES.items()
            for i, x in enumerate(vs)]


@pytest.mark.parametrize(("name", "sample"), _VALID)
def test_valid_sample(name: str, sample: dict[str, Any]) -> None:
    """合法样本通过。"""
    _validator(name).validate(sample)


@pytest.mark.parametrize(("name", "sample"), _INVALID)
def test_invalid_sample(name: str, sample: dict[str, Any]) -> None:
    """非法样本不通过。"""
    assert not _validator(name).is_valid(sample)


def test_format_checker_enforced() -> None:
    """format checker 真在生效：畸形时间必须被拒（缺 rfc3339-validator 时会静默放过）。"""
    ev = copy.deepcopy(s.STAGE_EVENT_VALID[0])
    ev["at"] = "yesterday"
    assert not _validator("stage-event").is_valid(ev)


@pytest.mark.parametrize("card", s.INVALID_CARDS)
def test_invalid_cards_rejected(card: dict[str, Any]) -> None:
    """卡片按 kind 严格判别：串字段、未知种类、缺 kind 都不通过。"""
    m = copy.deepcopy(s.CONVERSATION_MESSAGE_VALID[0])
    m["cards"] = [card]
    assert not _validator("conversation-message").is_valid(m)


def test_concern_options_not_empty() -> None:
    """concern 卡片至少一个选项。"""
    m = copy.deepcopy(s.CONVERSATION_MESSAGE_VALID[0])
    m["cards"] = [{"kind": "concern", "summary": "x", "options": []}]
    assert not _validator("conversation-message").is_valid(m)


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


def test_v1_message_samples_unchanged() -> None:
    """第一版的两条合法消息原样排在前面，第二版样例只追加在后。"""
    assert [m["id"] for m in s.CONVERSATION_MESSAGE_VALID[:2]] == ["m-1", "m-2"]


def _inquiry_card(message: dict[str, Any]) -> dict[str, Any]:
    """从消息里取出查证卡。"""
    return next(c for c in message["cards"] if c["kind"] == "inquiry")


def test_inquiry_source_pair_strict() -> None:
    """查证卡的出处必须是（标题，链接）两元数组，少一项、多一项都不收。"""
    v = _validator("conversation-message")
    m = copy.deepcopy(s.CONVERSATION_MESSAGE_VALID[2])
    v.validate(m)
    _inquiry_card(m)["sources"] = [["标题"]]
    assert not v.is_valid(m)
    _inquiry_card(m)["sources"] = [["标题", "https://example.com", "多余"]]
    assert not v.is_valid(m)


V3_CARD_KINDS = ("cross_compartment", "org_item", "market_risk", "skill_proposal")


def test_v3_cards_sample_covers_every_new_kind() -> None:
    """第三版样例消息含四种新卡、过校验，且排在前面的样例之后。"""
    m = s.CONVERSATION_MESSAGE_VALID[-1]
    assert m["id"] == "m-7"
    assert {c["kind"] for c in m["cards"]} == set(V3_CARD_KINDS)
    _validator("conversation-message").validate(m)


@pytest.mark.parametrize("kind", V3_CARD_KINDS)
def test_v3_cards_require_every_field_and_no_extra(kind: str) -> None:
    """第三版四张卡：任一字段缺了不收，多一个字段也不收。"""
    v = _validator("conversation-message")
    card = next(c for c in s.CONVERSATION_MESSAGE_VALID[-1]["cards"] if c["kind"] == kind)
    for key in card:
        if key == "kind":
            continue
        m = copy.deepcopy(s.CONVERSATION_MESSAGE_VALID[0])
        m["cards"] = [{k: val for k, val in card.items() if k != key}]
        assert not v.is_valid(m), key
    m = copy.deepcopy(s.CONVERSATION_MESSAGE_VALID[0])
    m["cards"] = [{**card, "extra": 1}]
    assert not v.is_valid(m)
