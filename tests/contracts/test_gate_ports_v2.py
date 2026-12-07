"""闸门端口第二版加法的契约测试（W3-0 契约稿第 3.1 节）。

只查形状：第一版字段的顺序与默认值不变，新字段都追加在末尾、默认为空；新值类型冻结；
标注在运行时能解析；两个新错误的错误码。判定表、授权查找等行为由各自的契约套件测。
"""

from __future__ import annotations

import dataclasses
import typing
from datetime import UTC, datetime

import pytest

from server.kernel.errors import ConflictError
from server.kernel.gate.ports import (
    Basis,
    Counterparty,
    DecisionNotWaiting,
    EffectClass,
    GateDecision,
    GateFacts,
    GateRequest,
    GrantLookup,
    GrantMatch,
    Origin,
    OwnerSaidSeal,
    OwnerWords,
    SilenceIntent,
    SilenceNotDue,
    SilencePlan,
    SilencePlanner,
)
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

A = scope_for("own_a")

V1_FIELDS = ["scope", "effect", "action", "target", "input_labels", "origin", "summary",
             "change", "touches", "purpose", "idempotency_key"]


def test_gate_request_v1_fields_first_and_v2_fields_default_none() -> None:
    """第一版十一个字段在前、顺序不变；第二版六个字段紧随其后，默认都是 ``None``。

    第三版（W4-0 契约稿第 4.1 节）只在第二版之后再追加，前十七个字段的名字与顺序不变。
    """
    names = [f.name for f in dataclasses.fields(GateRequest)]
    assert names[:11] == V1_FIELDS
    assert names[11:17] == ["facts", "evidence_ref", "on_silence", "deferral_ref", "claimed_origin",
                            "owner_seal"]
    assert names[17:] == ["target_compartment", "cross_compartment_confirmed", "seat_seal"]
    r = GateRequest(A, EffectClass.OUTWARD, "x.y", None, (OWNER_LABEL,), Origin.OWNER_SAID, "s")
    assert (r.facts, r.evidence_ref, r.on_silence, r.deferral_ref, r.claimed_origin,
            r.owner_seal) == (None,) * 6


def test_gate_decision_positional_three_still_work() -> None:
    """第一版按位置给三个参数照旧能造；第二版的依据、授权号、等到几点默认为空。"""
    d = GateDecision("allow", "r", "dec_1")
    assert (d.basis, d.grant_id, d.wait_until) == (None, None, None)
    assert [f.name for f in dataclasses.fields(GateDecision)] == [
        "verdict", "reason", "decision_id", "basis", "grant_id", "wait_until"]


def test_gate_facts_defaults_and_frozen() -> None:
    """事实全部带默认值（空元组或 ``None``），且不可改。"""
    f = GateFacts()
    assert f.counterparty == () and f.content == () and f.carried_labels == ()
    assert f.reply is f.window is f.deadline is f.answers is f.draft_ref is f.channel is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.answers = "inv_1"  # type: ignore[misc]


def test_value_types_frozen_and_defaults() -> None:
    """对方、戳、授权命中、久不回规划都是冻结值；``GrantMatch.version`` 默认为空。"""
    who = Counterparty("ent_1", "老张")
    seal = OwnerSaidSeal(b"\x00" * 32)
    match = GrantMatch("grt_1", "老周约的会，工作时间不冲突就接")
    at = datetime(2026, 12, 3, 9, tzinfo=UTC)
    plan = SilencePlan(at, None)
    assert match.version is None and plan.remind_at is None
    for value, field in ((who, "said_as"), (seal, "mac"), (match, "summary"),
                         (plan, "wait_until")):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(value, field, None)


def test_literals_exact() -> None:
    """第二版的依据三种在前、顺序不变，第三版只追加席位验收；久不回的打算只有两种（ADR 0035 第 2 条）。"""
    assert typing.get_args(Basis) == ("owner_said", "grant", "silence_rule", "seat_accepted")
    assert typing.get_args(SilenceIntent) == ("do", "skip")


def test_type_hints_resolve_at_runtime() -> None:
    """新旧值类型的标注在运行时都能解析（命令总线与留痕靠它）。"""
    for cls in (GateRequest, GateDecision, GateFacts, Counterparty, GrantMatch, SilencePlan,
                OwnerSaidSeal):
        typing.get_type_hints(cls)   # 不抛 NameError


def test_protocol_methods_present() -> None:
    """三个新端口协议带着契约稿写的方法。"""
    assert {"match", "mark_used"} <= set(dir(GrantLookup))
    assert "plan" in dir(SilencePlanner)
    assert "vouch" in dir(OwnerWords)


def test_new_errors_codes() -> None:
    """两个新错误都是冲突类，错误码逐字。"""
    assert issubclass(DecisionNotWaiting, ConflictError)
    assert DecisionNotWaiting.code == "decision_not_waiting"
    assert issubclass(SilenceNotDue, ConflictError)
    assert SilenceNotDue.code == "silence_not_due"
