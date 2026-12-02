"""L8 配置段、事件模型与消息形状的测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

from server.contexts.steward import events
from server.contexts.steward.domain.claims import Claim
from server.contexts.steward.domain.messages import (
    Attachment,
    ConcernCard,
    DecisionCard,
    Message,
    ProfileProposalCard,
    ResultCard,
    SoulProposalCard,
    UndoCard,
    message_body,
    message_from_body,
    message_json,
)
from server.kernel.config_sections.steward import StewardSection
from server.kernel.events.registry import registered
from server.kernel.scope import OWNER_LABEL

SCHEMA_PATH = (
    Path(__file__).resolve().parents[3] / "spec/experience/v1/conversation-message.schema.json")

_EVENT_MODELS = (
    events.MessageReceived, events.AckSent, events.ReplySent, events.ItemFiled,
    events.ConcernRaised, events.BriefComposed, events.ConcernDismissed,
    events.FollowUpNudged, events.SoulChanged, events.ProfileChanged,
)


def test_ack_window_default_and_cap() -> None:
    """回执窗口缺省 3 秒，超过 5 秒拒绝。"""
    assert StewardSection().ack_window_seconds == 3.0
    with pytest.raises(ValidationError):
        StewardSection(ack_window_seconds=5.1)


def test_max_surfaced_range() -> None:
    """一次最多禀报 1 到 3 件。"""
    for bad in (0, 4):
        with pytest.raises(ValidationError):
            StewardSection(max_surfaced=bad)
    assert StewardSection().max_surfaced == 3


def test_butler_commands_default() -> None:
    """管家可调命令的缺省清单。"""
    assert "agenda.create_todo" in StewardSection().butler_commands
    assert "steward.set_outward_name" not in StewardSection().butler_commands


def test_event_models_forbid_extra() -> None:
    """十个事件模型都禁止多余字段，并已登记。"""
    assert len(_EVENT_MODELS) == 10
    for model in _EVENT_MODELS:
        assert model.model_config.get("extra") == "forbid"
    reply = registered("steward.ReplySent")
    assert {"asks_owner", "proactive"} <= set(reply.model_fields)
    assert "surfaced" in registered("steward.ConcernRaised").model_fields


def _sample() -> Message:
    """带四种卡片的一条管家消息。"""
    at = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    return Message(
        id="msg_1", role="butler", text="好的", at=at,
        attachments=(Attachment("att_1", "a.pdf", "application/pdf", 12),),
        commission_ids=("com_1",),
        cards=(
            ResultCard("结果", ("art_1",)), DecisionCard("dec_1", "要不要"),
            ConcernCard("有冲突", ("改期", "不管")), UndoCard("und_1", "已记下", at),
        ),
        label=OWNER_LABEL, n=3,
        claims=(Claim("好的", "fact", "as_1"),), asks_owner=True, proactive=False,
        reply_to="msg_0")


def test_message_json_matches_schema() -> None:
    """对外 JSON（含可选的 claims 与魂提议卡）合契约；去掉 claims 也合；body 与 Message 互逆。"""
    m = _sample()
    data = message_json(m)
    assert data["claims"]
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
    validator.validate(data)
    data.pop("claims")
    validator.validate(data)
    proposal = message_json(Message("msg_3", "butler", "改魂？", m.at, (), (),
                                    (SoulProposalCard("摘要", "新魂"),), OWNER_LABEL, 5))
    validator.validate(proposal)
    assert message_from_body(message_body(m)) == m


def test_soul_proposal_card_roundtrip() -> None:
    """魂提议卡片输出 soul_proposal，并能还原。"""
    at = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    m = Message("msg_2", "butler", "改魂？", at, (), (), (SoulProposalCard("摘要", "新魂"),),
                OWNER_LABEL, 4)
    assert message_json(m)["cards"] == [
        {"kind": "soul_proposal", "summary": "摘要", "text": "新魂"}]
    assert message_from_body(message_body(m)) == m


def test_profile_proposal_card_schema() -> None:
    """名字与对外名义提议卡合契约（没提议的那样为 null）；不认识的对外名义、多余字段不合。"""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker())
    at = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
    m = Message("msg_4", "butler", "改名？", at, (), (),
                (ProfileProposalCard("对外用主人名义", None, "always_as_owner"),), OWNER_LABEL, 6)
    data = message_json(m)
    validator.validate(data)
    assert message_from_body(message_body(m)) == m
    bad = dict(data["cards"][0], outward_mode="as_anyone")
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(dict(data, cards=[bad]))
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(dict(data, cards=[dict(data["cards"][0], extra=1)]))
