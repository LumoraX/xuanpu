"""治理事件的第二版加法（W3-0 契约稿第 10.1、10.2 节；W3-0b 计划 Task 3）。"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

import server.contexts.governance.events  # noqa: F401 —— 导入即登记
from server.kernel.events.registry import registered, validate_payload

AT = "2026-12-03T09:00:00Z"

NEW_EVENTS: dict[str, dict[str, Any]] = {
    "governance.GrantProposed": {
        "grant_id": "grt_1", "summary": "老张约的会你替我回", "effect": "commitment",
        "actions": ["outbound.respond_invite"], "until": AT, "source_message_id": None,
    },
    "governance.GrantConfirmed": {"grant_id": "grt_1", "until": AT},
    "governance.GrantExtended": {"grant_id": "grt_1", "until": AT},
    "governance.GrantRevoked": {"grant_id": "grt_1"},
    "governance.GrantExpired": {"grant_id": "grt_1"},
    "governance.GrantScheduleDue": {"grant_id": "grt_1", "run_key": "grant:grt_1:2026-12-03"},
    "governance.GrantUsed": {
        "grant_id": "grt_1", "decision_id": "dec_1", "action": "outbound.send",
        "counterparty_ids": ["c1"],
    },
    "governance.SilenceScheduled": {
        "decision_id": "dec_1", "wait_until": AT, "remind_at": None, "on_silence": "do",
    },
    "governance.SilenceReminded": {
        "decision_id": "dec_1", "wait_until": AT, "notification_id": "ntf_1",
    },
    "governance.SilenceSettled": {
        "decision_id": "dec_1", "act": True, "reason": "到点没回", "deferral_ref": "dfr_1",
    },
    "governance.SilenceSettingsChanged": {"enabled": True, "hours": 8},
    "governance.DecisionWithdrawn": {
        "decision_id": "dec_1", "reason": "对方取消了", "deferral_ref": None,
    },
}

GATE_DECIDED_V1 = {
    "decision_id": "dec_1", "effect": "outward", "action": "outbound.send",
    "target": "c1", "verdict": "confirm", "rule": "R3", "summary": "发消息",
    "tainted": False, "origin": "butler_drafted", "change": "create",
}


def test_twelve_new_events() -> None:
    """新事件正好十二个。"""
    assert len(NEW_EVENTS) == 12


@pytest.mark.parametrize("name", sorted(NEW_EVENTS))
def test_events_v2(name: str) -> None:
    """每个新事件按契约载荷校验通过，多一个键被拒。"""
    model = registered(name)
    model.model_validate(NEW_EVENTS[name])
    with pytest.raises(ValidationError):
        model.model_validate({**NEW_EVENTS[name], "x": 1})


@pytest.mark.parametrize("name", sorted(NEW_EVENTS))
def test_new_events_require_every_key(name: str) -> None:
    """新事件的每个键都必填（可空的也要写明 ``None``）。"""
    payload = NEW_EVENTS[name]
    for key in payload:
        with pytest.raises(ValidationError):
            registered(name).model_validate({k: v for k, v in payload.items() if k != key})


def test_silence_settled_registered() -> None:
    """``registered`` 认得久不回的结论。"""
    registered("governance.SilenceSettled")


def test_gate_decided_v1_payload_unchanged() -> None:
    """第一版 10 个键的 ``GateDecided`` 照样通过，落库形状逐字不变。"""
    assert validate_payload("governance.GateDecided", GATE_DECIDED_V1) == GATE_DECIDED_V1
    nine = {k: v for k, v in GATE_DECIDED_V1.items() if k != "change"}
    assert validate_payload("governance.GateDecided", nine) == {**nine, "change": None}


def test_gate_decided_new_keys_only_when_set() -> None:
    """``GateDecided`` 的新键只在有值时写；``None`` 不落库。"""
    payload = {
        **GATE_DECIDED_V1, "basis": "grant", "grant_id": "grt_1", "wait_until": None,
        "on_silence": None, "claimed_origin": "owner_said", "draft_ref": "drf_1",
        "answers": None, "deadline": AT,
    }
    out = validate_payload("governance.GateDecided", payload)
    assert out == {
        **GATE_DECIDED_V1, "basis": "grant", "grant_id": "grt_1",
        "claimed_origin": "owner_said", "draft_ref": "drf_1",
        "deadline": "2026-12-03T09:00:00Z",
    }
    with pytest.raises(ValidationError):
        validate_payload("governance.GateDecided", {**GATE_DECIDED_V1, "basis": "guess"})


def test_decision_requested_new_keys_only_when_set() -> None:
    """``DecisionRequested`` 第一版载荷不变；新键有值才写。"""
    v1 = {"decision_id": "dec_1", "kind": "confirm", "summary": "发消息"}
    assert validate_payload("governance.DecisionRequested", v1) == v1
    out = validate_payload("governance.DecisionRequested", {
        **v1, "wait_until": AT, "draft_ref": None, "action": "outbound.send"})
    assert out == {**v1, "wait_until": "2026-12-03T09:00:00Z", "action": "outbound.send"}


def test_decision_made_new_keys_only_when_given() -> None:
    """``DecisionMade`` 第一版载荷不变；第二版写明的两个键（含空）照写。"""
    v1 = {"decision_id": "dec_1", "resolution": "approved"}
    assert validate_payload("governance.DecisionMade", v1) == v1
    v2 = {**v1, "deferral_ref": None, "action": "outbound.send"}
    assert validate_payload("governance.DecisionMade", v2) == v2
    with pytest.raises(ValidationError):
        validate_payload("governance.DecisionMade", {**v1, "resolution": "silence_act"})


def test_payload_roundtrip_stable() -> None:
    """落库形状再校验一次仍是同一份（读方 ``model_validate`` 后可再存）。"""
    cases: list[tuple[str, dict[str, Any]]] = [
        ("governance.GateDecided", {**GATE_DECIDED_V1, "basis": "owner_said"}),
        ("governance.DecisionMade", {"decision_id": "d", "resolution": "rejected",
                                     "deferral_ref": None, "action": "a"}),
    ]
    for name, payload in cases:
        once = validate_payload(name, payload)
        assert validate_payload(name, once) == once
