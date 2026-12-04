"""第二版对话卡片与两种关注（契约稿第 6.2、6.3 节）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from server.contexts.steward.domain.attention import Candidate, score
from server.contexts.steward.domain.messages import (
    ConsultCard,
    DecisionCard,
    DraftCard,
    GrantCard,
    InquiryCard,
    Message,
    _card_from_json,
    _card_json,
    message_body,
    message_from_body,
    message_json,
)
from server.contexts.steward.events import ConcernRaised
from server.kernel.scope import OWNER_LABEL

_VALIDATOR = Draft202012Validator(
    json.loads((Path(__file__).resolve().parents[3]
                / "spec/experience/v1/conversation-message.schema.json").read_text("utf-8")),
    format_checker=FormatChecker())

T = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)


def test_decision_card_v1_json() -> None:
    """第一版的等我卡 JSON 逐字不变：四个新字段为空不出键。"""
    assert _card_json(DecisionCard("dec_1", "发给老张")) == {
        "kind": "decision", "decision_id": "dec_1", "summary": "发给老张"}


def test_decision_card_v2_json() -> None:
    """带等到几点与到点办法的等我卡多出这两个键，没值的键不出；往返相等。"""
    card = DecisionCard("dec_1", "发给老张", wait_until=T, on_silence="do")
    data = _card_json(card)
    assert data == {"kind": "decision", "decision_id": "dec_1", "summary": "发给老张",
                    "wait_until": T.isoformat(), "on_silence": "do"}
    assert _card_from_json(data) == card
    full = DecisionCard("dec_2", "s", wait_until=T, on_silence="skip", basis="grant",
                        draft_ref="drf_1")
    assert _card_from_json(_card_json(full)) == full


def _new_cards() -> tuple[DraftCard | GrantCard | InquiryCard | ConsultCard, ...]:
    """四种新卡，各有全填与只填必填字段的。"""
    return (
        DraftCard("drf_1", "mail", ("老张",), "晚到", "老张，我晚十分钟到", "owner",
                  decision_id="dec_1"),
        DraftCard("drf_2", "message", (), None, "好", "butler_unconfirmed"),
        GrantCard("grt_1", "active", "老周约的会", ("老周",), ("回会议邀请",),
                  ("只在工作日",), T, "grant"),
        InquiryCard("inq_1", "这家店周日开不开", "resolved", ("官网写周日 10 点开门",),
                    (("官网", "https://example.com/hours"),), agreeing_sources=2),
        InquiryCard("inq_2", "q", "open", (), ()),
        ConsultCard("cns_1", "合同有没有坑", ("a-law", "a-fin"), "concluded",
                    conclusion="有两处", disagreements=("违约金",)),
        ConsultCard("cns_2", "q", (), "running"),
    )


def test_new_cards_roundtrip_and_schema() -> None:
    """四种新卡总出全部键、过 schema 校验、存库往返相等。"""
    m = Message(id="m-1", role="butler", text="这几件等你看", at=T, attachments=(),
                commission_ids=(), cards=_new_cards(), label=OWNER_LABEL, n=1)
    data = message_json(m)
    _VALIDATOR.validate(data)
    assert data["cards"][1]["decision_id"] is None
    assert data["cards"][4]["agreeing_sources"] == 0
    assert data["cards"][6]["conclusion"] is None
    assert data["cards"][6]["disagreements"] == []
    assert message_from_body(message_body(m)) == m


def test_unknown_kind_still_raises() -> None:
    """未知卡片类型照旧抛 ValueError。"""
    with pytest.raises(ValueError, match="poll"):
        _card_from_json({"kind": "poll"})


def test_concern_kinds() -> None:
    """两种新关注的影响分与事件取值。"""
    cand = Candidate(stable_id="s", kind="interest", ref=None, evidence_ref=None,
                     summary="x", urgency=1)
    assert score(cand) == 0.8
    contra = Candidate(stable_id="s", kind="contradiction", ref=None, evidence_ref=None,
                       summary="x", urgency=1)
    assert score(contra) == 0.75
    ConcernRaised(concern_id="c", kind="contradiction", score=0.75, surfaced=True, ref=None)
    ConcernRaised(concern_id="c", kind="interest", score=0.8, surfaced=False, ref=None)
