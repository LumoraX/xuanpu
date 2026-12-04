"""第 3 波新事件的载荷（契约稿第 10.2 节）：每个一条合法载荷能过，多一个键被拒。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

import server.contexts.memory.events
import server.contexts.workshop.events
import server.kernel.notify.events  # noqa: F401 —— 导入即登记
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


@pytest.mark.parametrize(("name", "payload"), MEMORY_WORKSHOP_SAMPLES + NOTIFY_SAMPLES)
def test_v2_event_payload_valid_and_strict(name: str, payload: dict[str, Any]) -> None:
    """合法载荷原样通过；多一个键被拒。"""
    model = registered(name)
    assert model.model_validate(payload).model_dump() == payload
    with pytest.raises(ValidationError):
        model.model_validate({**payload, "value": "不该进事件的原文"})


@pytest.mark.parametrize(("name", "payload"), [
    ("memory.RelationLinked", {**MEMORY_WORKSHOP_SAMPLES[0][1], "by": "stranger"}),
    ("workshop.ConsultConcluded", {**MEMORY_WORKSHOP_SAMPLES[5][1], "state": "running"}),
    ("notify.PushUnsubscribed", {**NOTIFY_SAMPLES[1][1], "reason": "stranger"}),
    ("notify.DeliveryFinished", {**NOTIFY_SAMPLES[2][1], "channel": "sms"}),
])
def test_v2_event_literal_fields_checked(name: str, payload: dict[str, Any]) -> None:
    """``by``、``state``、``reason``、``channel`` 只收契约稿列出的取值。"""
    with pytest.raises(ValidationError):
        registered(name).model_validate(payload)


def test_push_subscribed_ua_hint_max_40() -> None:
    """``ua_hint`` 最多 40 字：41 字被拒。"""
    model = registered("notify.PushSubscribed")
    ok = {**NOTIFY_SAMPLES[0][1], "ua_hint": "浏" * 40}
    assert model.model_validate(ok).model_dump() == ok
    with pytest.raises(ValidationError):
        model.model_validate({**ok, "ua_hint": "浏" * 41})
