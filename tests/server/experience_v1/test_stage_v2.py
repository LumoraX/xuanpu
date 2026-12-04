"""第 3 波新事件的舞台短句（W3-0 契约稿第 10.2 节；W3-0b 计划 Task 17）。

短句中英逐字照契约稿；「不上舞台」的一个都不进表；执行者不是管家或匠人的照旧过滤（开工前收口
C28：舞台规则不放宽）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

import pytest

from server.composition import import_event_modules
from server.contexts.experience.stage import stage_event
from server.contexts.experience.stage.mapping import STAGE_RULES
from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.registry import registered
from server.kernel.scope import OWNER_LABEL, Actor, OwnerId

T0 = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)

# (事件类型, 载荷, 中文, 英文, 等主人)
V2_ROWS: list[tuple[str, dict[str, Any], str, str, bool]] = [
    ("outbound.DraftCreated", {}, "拟了一份稿", "Drafted a message", False),
    ("outbound.DraftEdited", {}, "改了拟稿", "Revised the draft", False),
    ("outbound.Sent", {}, "发出去了", "Sent it", False),
    ("outbound.SendFailed", {"outcome": "failed"}, "没发出去", "Couldn't send", False),
    ("outbound.SendFailed", {"outcome": "unknown"}, "没发出去", "Couldn't send", True),
    ("outbound.InviteCancelled", {}, "撤回了邀请", "Withdrew the invite", False),
    ("outbound.InvitationAnswered", {}, "回了邀请", "Answered an invite", False),
    ("governance.GrantProposed", {}, "复述了一条长期授权", "Proposed a standing grant", True),
    ("governance.GrantUsed", {}, "按长期授权办了", "Acted on a standing grant", False),
    ("governance.SilenceReminded", {}, "提醒你还没回", "Reminded you", True),
    ("governance.SilenceSettled", {"act": True}, "你没回，我按说好的办了",
     "You didn't reply, so I went ahead", False),
    ("governance.SilenceSettled", {"act": False}, "你没回，这件先不办",
     "You didn't reply, so I held off", False),
    ("governance.DecisionWithdrawn", {}, "收回了一件等你定的事", "Withdrew a pending item", False),
    ("steward.InquiryOpened", {}, "去外面查证", "Went to check", False),
    ("steward.InquiryProgressed", {}, "查到一些", "Found something", False),
    ("steward.InquiryResolved", {}, "查证完了", "Finished checking", False),
    ("memory.ContradictionFound", {}, "发现说法对不上", "Spotted a contradiction", False),
    ("workshop.ConsultStarted", {}, "请几位匠人会诊", "Called a consult", False),
    ("workshop.ConsultConcluded", {}, "会诊有了结论", "The consult concluded", False),
]

NOT_ON_STAGE = (
    "outbound.DraftDiscarded", "outbound.InvitationSeen", "governance.GrantConfirmed",
    "governance.GrantExtended", "governance.GrantRevoked", "governance.GrantExpired",
    "governance.GrantScheduleDue", "governance.SilenceScheduled",
    "governance.SilenceSettingsChanged", "steward.InquiryShelved", "memory.RelationLinked",
    "memory.RelationUnlinked", "memory.ContradictionResolved", "notify.PushSubscribed",
    "notify.PushUnsubscribed",
)
"""契约稿第 10.2 节里「不上舞台」的事件。"""


def envelope(type: str, payload: dict[str, Any], *,
             actor: Literal["butler", "system"] = "butler") -> EventEnvelope:
    """一条执行者为 ``actor`` 的事件。"""
    return EventEnvelope(event_id="evt_1", owner_id=OwnerId("own_a"), seq=1, type=type,
                         actor=Actor(actor, actor), label=OWNER_LABEL, at=T0,
                         commission_id=None, causation_id=None, payload=payload)


@pytest.mark.parametrize(("type", "payload", "zh", "en", "waiting"), V2_ROWS)
def test_v2_rows(type: str, payload: dict[str, Any], zh: str, en: str, waiting: bool) -> None:
    """每一行：中英短句逐字、「等主人」照契约稿。"""
    for locale, phrase in (("zh", zh), ("en", en)):
        item = stage_event(envelope(type, payload), locale=locale)
        assert item is not None
        assert item["action"] == phrase
        assert item["waiting_for_owner"] is waiting


def test_silence_settled_two_phrases() -> None:
    """久不回的结论按 ``act`` 选两句之一。"""
    went = stage_event(envelope("governance.SilenceSettled", {"act": True}), locale="zh")
    held = stage_event(envelope("governance.SilenceSettled", {"act": False}), locale="zh")
    assert went is not None and went["action"] == "你没回，我按说好的办了"
    assert held is not None and held["action"] == "你没回，这件先不办"


@pytest.mark.parametrize("type", NOT_ON_STAGE)
def test_not_on_stage(type: str) -> None:
    """「不上舞台」的不进表：执行者是管家也映射为 None。"""
    assert type not in STAGE_RULES
    assert stage_event(envelope(type, {}), locale="zh") is None


def test_system_actor_filtered() -> None:
    """执行者是系统的照旧不上舞台（舞台规则不放宽，C28）。"""
    env = envelope("governance.SilenceSettled", {"act": True}, actor="system")
    assert stage_event(env, locale="zh") is None


def test_rule_types_registered() -> None:
    """表里的每种事件都已登记（没有拼错的类型）。"""
    import_event_modules()
    for type in STAGE_RULES:
        registered(type)
