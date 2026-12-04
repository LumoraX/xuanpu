"""第 3 波新事件的载荷（契约稿第 10.2 节）：每个一条合法载荷能过，多一个键被拒。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

import server.contexts.memory.events
import server.contexts.workshop.events
import server.kernel.notify.events  # noqa: F401 —— 导入即登记
from server.composition import import_event_modules
from server.kernel.events.registry import registered

MEMORY_WORKSHOP_SAMPLES: list[tuple[str, dict[str, Any]]] = [
    ("memory.RelationLinked", {"relation_id": "rel_1", "subject_id": "ent_zhou",
                               "predicate": "rel.colleague", "object_id": "ent_li",
                               "assertion_id": "asr_1", "by": "owner"}),
    ("memory.RelationUnlinked", {"relation_id": "rel_1"}),
    ("memory.ContradictionFound", {"contradiction_id": "ctr_1", "subject_id": "ent_li",
                                   "predicate": "works_at",
                                   "assertion_ids": ["asr_1", "asr_2"]}),
    ("memory.ContradictionResolved", {"contradiction_id": "ctr_1", "kept_assertion_id": None}),
    ("workshop.ConsultStarted", {"consult_id": "cns_1", "artisan_ids": ["writer", "researcher"],
                                 "job_ids": ["job_1", "job_2"]}),
    ("workshop.ConsultConcluded", {"consult_id": "cns_1", "state": "concluded", "agreements": 1,
                                   "disagreements": 2, "artifact_ids": ["art_1"]}),
]
"""每个新事件一条合法载荷。"""

NOTIFY_SAMPLES: list[tuple[str, dict[str, Any]]] = [
    ("notify.PushSubscribed", {"subscription_id": "psub_1", "endpoint_host": "push.example.com",
                               "ua_hint": "Firefox 132 on macOS"}),
    ("notify.PushUnsubscribed", {"subscription_id": "psub_1", "reason": "gone"}),
    ("notify.DeliveryFinished", {"notification_id": "ntf_1", "channel": "web_push",
                                 "outcome": "done", "error_code": None}),
]
"""通知的新事件，与 ``DeliveryFinished`` 加了 ``web_push`` 之后的一条载荷（契约稿第 9.4 节）。"""

OUTBOUND_INQUIRY_SAMPLES: list[tuple[str, dict[str, Any]]] = [
    ("outbound.DraftCreated", {"draft_id": "drf_1", "channel": "mail",
                               "recipient_ids": ["fake.contact:1"], "origin": "owner_said"}),
    ("outbound.DraftEdited", {"draft_id": "drf_1", "version": 2, "by": "owner"}),
    ("outbound.DraftDiscarded", {"draft_id": "drf_1", "by": "butler", "decision_id": None}),
    ("outbound.Sent", {"draft_id": "drf_1", "channel": "message",
                       "recipient_ids": ["fake.contact:1"], "decision_id": "dec_1",
                       "basis": "grant", "grant_id": "grt_1", "signed_as": "butler_unconfirmed",
                       "receipt_ref": "fake:receipt:1"}),
    ("outbound.SendFailed", {"draft_id": "drf_1", "channel": "mail", "decision_id": "dec_1",
                             "outcome": "unknown", "error_code": "send_rejected"}),
    ("outbound.InviteCancelled", {"draft_id": "drf_1", "decision_id": "dec_1",
                                  "receipt_ref": None}),
    ("outbound.InvitationSeen", {"invitation_id": "inv_1", "source_id": "src_cal",
                                 "start": datetime(2026, 12, 4, 2, tzinfo=UTC),
                                 "end": datetime(2026, 12, 4, 3, tzinfo=UTC),
                                 "organizer_id": None, "my_response": "needs_action"}),
    ("outbound.InvitationAnswered", {"invitation_id": "inv_1", "response": "tentative",
                                     "decision_id": "dec_1", "basis": "silence_rule",
                                     "grant_id": None}),
    ("steward.InquiryOpened", {"inquiry_id": "inq_1", "kind": "watch", "urgency": "lead",
                               "trigger": "gap", "question": "老周现在在哪家公司",
                               "max_searches": 3}),
    ("steward.InquiryProgressed", {"inquiry_id": "inq_1", "step": "read", "count": 2}),
    ("steward.InquiryResolved", {"inquiry_id": "inq_1", "findings": 2,
                                 "assertion_ids": ["asr_1"], "agreeing_sources": 2}),
    ("steward.InquiryShelved", {"inquiry_id": "inq_1", "reason": "search_unavailable"}),
]
"""对外发送（N1）与查证（N4）的十二个事件，每个一条合法载荷（契约稿第 10.2 节）。"""

OUTBOUND_INQUIRY = [name for name, _ in OUTBOUND_INQUIRY_SAMPLES]


@pytest.mark.parametrize(("name", "payload"),
                         MEMORY_WORKSHOP_SAMPLES + NOTIFY_SAMPLES + OUTBOUND_INQUIRY_SAMPLES)
def test_v2_event_payload_valid_and_strict(name: str, payload: dict[str, Any]) -> None:
    """合法载荷原样通过；多一个键被拒。"""
    import_event_modules()
    model = registered(name)
    assert model.model_validate(payload).model_dump() == payload
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "value": "不该进事件的原文"})


@pytest.mark.parametrize(("name", "payload"), [
    ("memory.RelationLinked", {**MEMORY_WORKSHOP_SAMPLES[0][1], "by": "stranger"}),
    ("workshop.ConsultConcluded", {**MEMORY_WORKSHOP_SAMPLES[5][1], "state": "running"}),
    ("notify.PushUnsubscribed", {**NOTIFY_SAMPLES[1][1], "reason": "stranger"}),
    ("notify.DeliveryFinished", {**NOTIFY_SAMPLES[2][1], "channel": "sms"}),
    ("outbound.DraftCreated", {**OUTBOUND_INQUIRY_SAMPLES[0][1], "origin": "owner_cited"}),
    ("outbound.DraftEdited", {**OUTBOUND_INQUIRY_SAMPLES[1][1], "by": "artisan"}),
    ("outbound.Sent", {**OUTBOUND_INQUIRY_SAMPLES[3][1], "basis": "habit"}),
    ("outbound.Sent", {**OUTBOUND_INQUIRY_SAMPLES[3][1], "signed_as": "assistant"}),
    ("outbound.SendFailed", {**OUTBOUND_INQUIRY_SAMPLES[4][1], "outcome": "done"}),
    ("outbound.InvitationSeen", {**OUTBOUND_INQUIRY_SAMPLES[6][1], "my_response": "maybe"}),
    ("outbound.InvitationAnswered", {**OUTBOUND_INQUIRY_SAMPLES[7][1],
                                     "response": "needs_action"}),
    ("steward.InquiryOpened", {**OUTBOUND_INQUIRY_SAMPLES[8][1], "trigger": "butler_bored"}),
    ("steward.InquiryShelved", {**OUTBOUND_INQUIRY_SAMPLES[11][1], "reason": "tired"}),
])
def test_v2_event_literal_fields_checked(name: str, payload: dict[str, Any]) -> None:
    """取值类字段（``by``、``state``、``reason``、``channel``、``origin``、``basis``……）只收
    契约稿列出的取值。"""
    import_event_modules()
    with pytest.raises(ValidationError):
        registered(name).model_validate(payload)


def test_push_subscribed_ua_hint_max_40() -> None:
    """``ua_hint`` 最多 40 字：41 字被拒。"""
    model = registered("notify.PushSubscribed")
    ok = {**NOTIFY_SAMPLES[0][1], "ua_hint": "浏" * 40}
    assert model.model_validate(ok).model_dump() == ok
    with pytest.raises(ValidationError):
        model.model_validate({**ok, "ua_hint": "浏" * 41})


def test_all_registered_after_import_event_modules() -> None:
    """按文件系统导入全部 ``events.py`` 之后，十二个事件都登记了。"""
    import_event_modules()
    for name in OUTBOUND_INQUIRY:
        registered(name)


def test_sent_payload_has_no_address_field() -> None:
    """``outbound.Sent`` 只放联系人号与回执引用，不放地址（契约稿第 7、10.2 节）。"""
    import_event_modules()
    fields = set(registered("outbound.Sent").model_fields)
    assert "address" not in fields
    assert fields == {"draft_id", "channel", "recipient_ids", "decision_id", "basis", "grant_id",
                      "signed_as", "receipt_ref"}


def test_inquiry_question_max_120() -> None:
    """``InquiryOpened.question`` 最多 120 字：121 字被拒。"""
    import_event_modules()
    model = registered("steward.InquiryOpened")
    ok = {**OUTBOUND_INQUIRY_SAMPLES[8][1], "question": "问" * 120}
    assert model.model_validate(ok).model_dump() == ok
    with pytest.raises(ValidationError):
        model.model_validate({**ok, "question": "问" * 121})
