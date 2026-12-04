"""第二版夹具的形状：卡片逐张过 conversation-message.schema.json，视图样例的键与 http-api.md「第二版接口」各节逐字一致。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

FIXTURES = Path(__file__).with_name("fixtures")
SPEC = Path(__file__).resolve().parents[3] / "spec"

DRAFT_VIEW = {"id", "version", "channel", "to", "cc", "subject", "body", "state", "decision_id",
              "wait_until", "on_silence", "sign_as", "created_at", "updated_at", "trust", "edited_by"}
GRANT_VIEW = {"id", "state", "summary", "effect", "actions", "counterparty", "conditions", "until",
              "schedule", "created_at", "confirmed_at", "revoked_at", "uses_count"}
INQUIRY_VIEW = {"id", "question", "kind", "urgency", "state", "findings", "agreeing_sources",
                "searches_used", "max_searches", "opened_at", "resolved_at", "next_check_at",
                "commission_id", "watch"}
CONSULT_VIEW = {"consult_id", "question", "state", "artisan_ids", "conclusion", "agreements",
                "disagreements", "artifact_ids"}
RELATION_VIEW = {"subject_id", "subject_name", "predicate", "predicate_text", "object_id", "object_name",
                 "assertion_ids", "provenance", "hops", "label", "relation_id"}
CONTRADICTION_VIEW = {"id", "subject_id", "subject_name", "predicate", "predicate_text", "assertion_ids",
                      "values", "found_at", "state", "kept_assertion_id", "label", "assertions"}
SEMANTIC = {"mode", "reason", "model", "eligible", "indexed", "max_rows"}
WATCH = {"decision_id", "summary", "action", "state", "on_silence", "wait_until", "remind_at",
         "held_reason", "created_at"}
DECISION_V1 = {"decision_id", "summary", "created_at", "commission_id"}
DECISION_V2 = DECISION_V1 | {"wait_until", "on_silence", "basis", "draft_ref", "action"}


def load(name: str) -> Any:
    """读一份第二版夹具。"""
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _message_validator() -> Draft202012Validator:
    """对话消息 schema 的校验器（带格式检查）。"""
    schema = json.loads((SPEC / "experience/v1/conversation-message.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


CARDS = load("cards")


@pytest.mark.parametrize("name", sorted(CARDS))
def test_card_fixture_passes_message_schema(name: str) -> None:
    """每张卡装进一条消息后过 schema。"""
    message = {"id": "m-" + name, "role": "butler", "text": "", "at": "2026-12-08T06:00:00Z",
               "attachments": [], "commission_ids": [], "cards": [CARDS[name]]}
    errors = [e.message for e in _message_validator().iter_errors(message)]
    assert errors == [], errors


def test_card_fixture_counts() -> None:
    """四种新卡各 2 份；带新字段的判定卡 3 份：do、skip、没有 wait_until。"""
    kinds = [card["kind"] for card in CARDS.values()]
    for kind in ("draft", "grant", "inquiry", "consult"):
        assert kinds.count(kind) == 2, kind
    decisions = [card for card in CARDS.values() if card["kind"] == "decision"]
    assert sorted(card.get("on_silence", "-") for card in decisions) == ["-", "do", "skip"]
    assert sum("wait_until" not in card for card in decisions) == 1


def test_view_fixtures_have_documented_keys() -> None:
    """视图样例的键与 http-api.md 的形状逐字一致。"""
    assert all(set(d) == DRAFT_VIEW for d in load("drafts")["drafts"])
    grants = load("grants")["grants"]
    assert all(set(g) == GRANT_VIEW for g in grants)
    assert {g["state"] for g in grants} == {"proposed", "active", "revoked", "expired"}
    assert all(set(u) == {"at", "decision_id", "action", "counterparty_ids"} for u in load("grant-uses")["uses"])
    assert all(set(i) == INQUIRY_VIEW for i in load("inquiries")["inquiries"])
    assert all(set(c) == CONSULT_VIEW for c in load("consults").values())
    related = load("relations")
    assert set(related) == {"relations", "semantic"}
    assert all(set(r) == RELATION_VIEW for r in related["relations"])
    assert all(set(c) == CONTRADICTION_VIEW for c in load("contradictions")["contradictions"])
    semantic = load("semantic")
    assert all(set(s) == SEMANTIC for s in semantic.values())
    assert len(semantic) == 7
    assert set(load("silence-settings")) == {"enabled", "hours", "updated_at"}
    assert all(set(w) == WATCH for w in load("silence-watches")["data"]["watches"])
    decisions = load("decisions")
    assert all(set(d) == DECISION_V1 for d in decisions["v1"]["decisions"])
    assert all(set(d) == DECISION_V2 for d in decisions["v2"]["decisions"])


def test_v1_card_golden_covers_every_first_version_kind() -> None:
    """旧卡 DOM 快照覆盖第一版的六种卡、中英各一份。"""
    golden = load("v1-cards-dom")
    assert {card["kind"] for card in golden["cards"]} == {
        "result", "decision", "concern", "undo", "soul_proposal", "profile_proposal"}
    assert set(golden["dom"]) == {"zh", "en"}
