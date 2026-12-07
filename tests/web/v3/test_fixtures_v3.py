"""第三版卡片夹具 Schema 校验：4 张新卡全部过 spec/experience/v1/conversation-message.schema.json。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

FIXTURES = Path(__file__).with_name("fixtures")
SPEC = Path(__file__).resolve().parents[3] / "spec"


def _load_cards() -> dict[str, Any]:
    """读取第三版卡片夹具。"""
    data: dict[str, Any] = json.loads((FIXTURES / "cards.json").read_text(encoding="utf-8"))
    return data


def _validator() -> Draft202012Validator:
    """构造带格式检查的对话消息校验器。"""
    schema = json.loads((SPEC / "experience/v1/conversation-message.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


CARDS = _load_cards()


@pytest.mark.parametrize("name", sorted(CARDS))
def test_v3_card_fixture_passes_message_schema(name: str) -> None:
    """每张第三版卡片放进对话消息后通过正式 JSON Schema 校验。"""
    message = {
        "id": "m-v3-" + name,
        "role": "butler",
        "text": "",
        "at": "2026-12-08T08:00:00Z",
        "attachments": [],
        "commission_ids": [],
        "cards": [CARDS[name]],
    }
    errors = [e.message for e in _validator().iter_errors(message)]
    assert errors == [], errors


def test_v3_card_fixtures_cover_all_four_kinds() -> None:
    """四张第三版新卡均有夹具覆盖。"""
    kinds = {card["kind"] for card in CARDS.values()}
    assert kinds == {"cross_compartment", "org_item", "market_risk", "skill_proposal"}
