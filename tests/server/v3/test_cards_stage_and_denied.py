"""第三版四张对话卡片、舞台 ``_V3_RULES`` 映射与管家拒绝清单测试（W4-0b Task 6）。

对照契约稿第 9.1、9.2、10.2、12.2 节验证：
- 四种新卡片的对外 JSON 全部通过 ``conversation-message.schema.json``，存库往返无损；
- 第 4 波要求上舞台的新事件在中英文 locale 下产出精确短句与 ``waiting_for_owner``，
  ``federation.EnvelopeReceived`` 仅在 ``topic == "assignment.dispatch"`` 时上舞台，
  非目标主题静默跳过不打 WARNING、坏载荷打 WARNING 跳过，不上舞台事件不进表，
  ``STAGE_ACTOR_KINDS`` 维持不放宽（C28），全部规则类型均已登记；
- 第三版全部只许主人/管理员执行的命令或前缀放进 ``StewardSection.butler_commands`` 时抛
  ``ValidationError``，允许管家调的第三版命令仍可放入。
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import ValidationError

from server.composition import import_event_modules
from server.contexts.experience.stage import STAGE_RULES, stage_event
from server.contexts.steward.domain.messages import (
    CrossCompartmentCard,
    MarketRiskCard,
    Message,
    OrgItemCard,
    SkillProposalCard,
    _card_from_json,
    _card_json,
    message_body,
    message_from_body,
    message_json,
)
from server.kernel.config_sections.steward import (
    BUTLER_DENIED_COMMANDS,
    BUTLER_DENIED_PREFIXES,
    StewardSection,
)
from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.registry import registered
from server.kernel.scope import OWNER_LABEL, Actor, OwnerId

_VALIDATOR = Draft202012Validator(
    json.loads((Path(__file__).resolve().parents[3]
                / "spec/experience/v1/conversation-message.schema.json").read_text("utf-8")),
    format_checker=FormatChecker(),
)

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


# ---- 1. 四种第三版对话卡片 ----


def _v3_cards() -> tuple[
    CrossCompartmentCard | OrgItemCard | MarketRiskCard | SkillProposalCard, ...
]:
    """四种第三版新卡，覆盖可空字段有值与为 None 两种情况。"""
    return (
        CrossCompartmentCard(
            decision_id="dec_cross_1",
            summary="要把私人隔间的日程带去组织隔间",
            from_compartments=("private",),
            to_compartment="realm:rlm_org_a",
            state="waiting",
        ),
        CrossCompartmentCard(
            decision_id="dec_cross_2",
            summary="要把两个隔间的材料汇总",
            from_compartments=("private", "realm:rlm_org_a"),
            to_compartment="realm:rlm_org_b",
            state="approved",
        ),
        OrgItemCard(
            item_kind="assignment",
            ref_id="asg_01",
            org_name="明德工作室",
            seat_name="合同初审",
            summary="请审核本周采购合同",
            due_at=T0,
            state="dispatched",
        ),
        OrgItemCard(
            item_kind="invite",
            ref_id="inv_01",
            org_name="明德工作室",
            seat_name=None,
            summary="邀请你加入组织玄圃",
            due_at=None,
            state="pending",
        ),
        MarketRiskCard(
            install_token="tok_risk_1",
            plugin_id="third.weather.helper",
            display_name="天气小助手",
            version="1.2.0",
            warnings=("not_from_official_market", "requests_network:api.weather.example"),
            network_hosts=("api.weather.example",),
            state="pending",
        ),
        SkillProposalCard(
            proposal_id="prp_01",
            plugin_id="owner.weekly.report",
            capability_kind="skill",
            title="每周五汇总进度",
            why_repeated="最近两周你交代了 3 次整理周报",
            tests_passed=4,
            eval_closure=0.92,
            previous_version=None,
            state="pending_owner",
        ),
        SkillProposalCard(
            proposal_id="prp_02",
            plugin_id="owner.contract.artisan",
            capability_kind="artisan",
            title="合同条款核对匠人",
            why_repeated="同类条款审阅已重复 4 次",
            tests_passed=7,
            eval_closure=0.88,
            previous_version="0.1.0",
            state="approved",
        ),
    )


def test_v3_cards_schema_and_roundtrip() -> None:
    """四种第三版卡片序列化全部过 schema 校验，存库往返无损。"""
    msg = Message(
        id="m-v3-1",
        role="butler",
        text="这几件事请过目",
        at=T0,
        attachments=(),
        commission_ids=(),
        cards=_v3_cards(),
        label=OWNER_LABEL,
        n=1,
    )
    data = message_json(msg)
    _VALIDATOR.validate(data)
    assert [c["kind"] for c in data["cards"]] == [
        "cross_compartment",
        "cross_compartment",
        "org_item",
        "org_item",
        "market_risk",
        "skill_proposal",
        "skill_proposal",
    ]
    assert data["cards"][2]["due_at"] == T0.isoformat()
    assert data["cards"][3]["seat_name"] is None
    assert data["cards"][3]["due_at"] is None
    assert data["cards"][5]["previous_version"] is None
    assert message_from_body(message_body(msg)) == msg
    for card in _v3_cards():
        assert _card_from_json(_card_json(card)) == card


# ---- 2. 第三版舞台短句 ----


# (事件类型, 载荷, 中文, 英文, 等主人)
V3_STAGE_ROWS: list[tuple[str, dict[str, Any], str, str, bool]] = [
    ("federation.EnvelopeReceived", {"topic": "assignment.dispatch"},
     "收到组织的交办", "Received an assignment from organization", False),
    ("organization.SeatHandedOver", {},
     "席位换了负责方", "Handed over a seat", False),
    ("organization.GoalSet", {},
     "更新了组织目标", "Updated organization goals", False),
    ("organization.GoalRetired", {},
     "更新了组织目标", "Updated organization goals", False),
    ("organization.AssignmentDispatched", {},
     "派活到席位", "Dispatched to a seat", False),
    ("organization.AssignmentAccepted", {},
     "验收了席位成果", "Accepted seat deliverable", False),
    ("governance.CrossCompartmentRequested", {},
     "等你确认跨隔间使用", "Waiting for cross-compartment approval", True),
    ("evolution.CapabilityProposed", {},
     "提议了一项新本事", "Proposed a new capability", True),
    ("steward.CorrectionLearned", {},
     "记住了你的纠正", "Noted your correction", False),
]

V3_NOT_ON_STAGE = (
    "federation.IdentityCreated",
    "federation.InviteIssued",
    "federation.MemberJoined",
    "federation.MemberLeft",
    "federation.EnvelopeSent",
    "organization.OrganizationCreated",
    "organization.SeatUpserted",
    "organization.AssignmentUpdated",
    "governance.CompartmentOpened",
    "governance.CompartmentExited",
    "plugins.MarketRiskPending",
    "plugins.PluginInstalled",
    "plugins.PluginToggled",
    "plugins.PluginRolledBack",
    "plugins.PluginUninstalled",
    "evolution.DraftChecked",
    "evolution.CapabilityApproved",
    "evolution.CapabilityRejected",
    "evolution.CapabilityRolledBack",
    "evolution.TrajectoryShared",
    "steward.PatternSpotted",
)
"""契约稿第 9.2 节中不上舞台的第 4 波事件。"""


def _envelope(type: str, payload: dict[str, Any], *,
              actor: Literal["butler", "artisan", "system", "owner"] = "butler") -> EventEnvelope:
    """构造一条用于舞台映射的测试事件信封。"""
    return EventEnvelope(
        event_id="evt_v3_1",
        owner_id=OwnerId("own_a"),
        seq=1,
        type=type,
        actor=Actor(actor, actor),
        label=OWNER_LABEL,
        at=T0,
        commission_id=None,
        causation_id=None,
        payload=payload,
    )


@pytest.mark.parametrize(("type", "payload", "zh", "en", "waiting"), V3_STAGE_ROWS)
def test_v3_stage_rows(type: str, payload: dict[str, Any], zh: str, en: str,
                       waiting: bool) -> None:
    """契约稿第 9.2 节每条上舞台的第 4 波事件：中英文短句与等主人标志逐字匹配。"""
    for locale, phrase in (("zh-CN", zh), ("en-US", en)):
        item = stage_event(_envelope(type, payload), locale=locale)
        assert item is not None
        assert item["action"] == phrase
        assert item["waiting_for_owner"] is waiting


def test_envelope_received_only_assignment_dispatch_on_stage(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``federation.EnvelopeReceived`` 仅 ``topic == "assignment.dispatch"`` 上舞台；
    其他合法主题静默返回 None 不打 WARNING；缺少或坏 topic 打 WARNING 返回 None。"""
    caplog.set_level(logging.WARNING, logger="server.contexts.experience.stage.mapping")
    assert stage_event(
        _envelope("federation.EnvelopeReceived", {"topic": "directory.sync"}), locale="zh"
    ) is None
    assert stage_event(
        _envelope("federation.EnvelopeReceived", {"topic": "receipt.ack"}), locale="en"
    ) is None
    assert not caplog.records

    assert stage_event(_envelope("federation.EnvelopeReceived", {}), locale="zh") is None
    assert stage_event(
        _envelope("federation.EnvelopeReceived", {"topic": 123}), locale="zh"
    ) is None
    assert len(caplog.records) == 2


@pytest.mark.parametrize("type", V3_NOT_ON_STAGE)
def test_v3_not_on_stage(type: str) -> None:
    """不上舞台的第 4 波事件不进 ``STAGE_RULES``，管家发也返回 None。"""
    assert type not in STAGE_RULES
    assert stage_event(_envelope(type, {}), locale="zh") is None


def test_v3_stage_keeps_actor_filter() -> None:
    """舞台执行者过滤不放宽（C28）：``system`` / ``owner`` 执行者仍不上舞台。"""
    for actor in ("system", "owner"):
        assert stage_event(
            _envelope("federation.EnvelopeReceived", {"topic": "assignment.dispatch"}, actor=actor),
            locale="zh",
        ) is None
        assert stage_event(
            _envelope("governance.CrossCompartmentRequested", {}, actor=actor),
            locale="zh",
        ) is None


def test_all_stage_rule_types_registered() -> None:
    """包含 ``_V3_RULES`` 在内的全部舞台规则事件类型均已在全局事件注册表登记。"""
    import_event_modules()
    for event_name in STAGE_RULES:
        registered(event_name)


# ---- 3. 管家拒绝清单 ----


V3_DENIED_COMMANDS = (
    "federation.issue_invite",
    "federation.accept_invite",
    "federation.leave",
    "market.install_official",
    "market.install_external",
    "plugins.toggle",
    "plugins.rollback",
    "plugins.uninstall",
    "evolution.approve_proposal",
    "evolution.reject_proposal",
    "evolution.rollback_capability",
    "evolution.share_conversation",
    "organization.create",
    "organization.upsert_seat",
    "organization.handover_seat",
    "organization.set_goal",
    "organization.retire_goal",
    "organization.upsert_rule",
    "organization.subscribe_event",
    "compartments.exit",
)


@pytest.mark.parametrize("command", V3_DENIED_COMMANDS)
def test_v3_denied_commands_rejected_by_steward_section(command: str) -> None:
    """契约稿第 10.2、12.2 节全部只许主人/管理员的命令放进 ``StewardSection`` 必抛 ``ValidationError``。"""
    with pytest.raises(ValidationError, match=command):
        StewardSection(butler_commands=(command,))


def test_v3_denied_constants_and_allowed_commands() -> None:
    """前缀与精确命令常数到位；允许管家调的第三版命令不在黑名单里。"""
    assert {"federation.", "market.", "plugins.", "evolution."} <= set(BUTLER_DENIED_PREFIXES)
    assert {
        "organization.create",
        "organization.upsert_seat",
        "organization.handover_seat",
        "organization.set_goal",
        "organization.retire_goal",
        "organization.upsert_rule",
        "organization.subscribe_event",
        "compartments.exit",
    } <= BUTLER_DENIED_COMMANDS
    # 允许管家调的命令（契约稿第 12.2 节）可以通过 StewardSection 校验
    section = StewardSection(butler_commands=(
        "organization.dispatch_seat",
        "compartments.respond_assignment",
        "learning.forget_correction",
    ))
    assert len(section.butler_commands) == 3
