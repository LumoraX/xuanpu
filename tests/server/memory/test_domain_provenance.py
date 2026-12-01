"""出处规则、偏好规则、敏感标签与排序键的测试（设计稿 5.3、5.5、5.6）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from server.contexts.memory.api import (
    AssertionDraft,
    PreferenceIsGrant,
    ProvenanceViolation,
    SubjectRef,
)
from server.contexts.memory.domain.errors import UnknownPredicate
from server.contexts.memory.domain.model import AssertionRecord, Revision
from server.contexts.memory.domain.provenance import (
    PROVENANCE_RANK,
    check_draft,
    effective_label,
    sort_key,
)
from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Compartment, Label

T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
INFERRED = Label(Compartment.private(), "inferred")
VERIFIED = Label(Compartment.private(), "verified")


def make(**kw: Any) -> AssertionDraft:
    """造一份草稿：缺省是主人说的、关于某人的职务。"""
    args: dict[str, Any] = {"subject": "ent_1", "predicate": "title", "value": "总监",
                            "provenance": "owner_said", "source_kind": "owner_message",
                            "source_ref": "msg_1", "label": OWNER_LABEL}
    args.update(kw)
    return AssertionDraft(**args)


def bypass(draft: AssertionDraft, **kw: Any) -> AssertionDraft:
    """绕过构造校验改字段（模拟绕过 ``__post_init__`` 的数据）。"""
    for key, value in kw.items():
        object.__setattr__(draft, key, value)
    return draft


def test_contract_draft_passes() -> None:
    """契约那份草稿：owner_said、conversation、source_ref=None 的偏好通过。"""
    draft = AssertionDraft(SubjectRef("self", "我"), "prefers", "喜欢茶", "owner_said",
                           "conversation", None, OWNER_LABEL)
    check_draft(draft, subject_kind="self")


def test_errors_are_value_errors() -> None:
    """两个新异常既是 ValueError 也是请求错误，错误码固定。"""
    assert issubclass(ProvenanceViolation, ValueError)
    assert issubclass(ProvenanceViolation, InvalidRequestError)
    assert ProvenanceViolation.code == "provenance_violation"
    assert issubclass(PreferenceIsGrant, ValueError)
    assert issubclass(PreferenceIsGrant, InvalidRequestError)
    assert PreferenceIsGrant.code == "preference_is_grant"


def test_external_must_be_pending() -> None:
    """外部内容：构造时就抛 ProvenanceViolation；绕过构造的，check_draft 再拦一次。"""
    with pytest.raises(ProvenanceViolation):
        make(label=EXTERNAL_LABEL)
    sneaky = bypass(make(), label=EXTERNAL_LABEL)
    with pytest.raises(ProvenanceViolation):
        check_draft(sneaky, subject_kind="person")
    check_draft(make(label=EXTERNAL_LABEL, provenance="pending", source_kind="observation"),
                subject_kind="person")


def test_external_value_capped() -> None:
    """外部值最长 500 字，501 字抛请求错误。"""
    ok = make(label=EXTERNAL_LABEL, provenance="pending", value="字" * 500)
    check_draft(ok, subject_kind="person")
    with pytest.raises(InvalidRequestError):
        check_draft(replace(ok, value="字" * 501), subject_kind="person")


@pytest.mark.parametrize(("provenance", "label", "source_ref", "ok"), [
    ("owner_said", OWNER_LABEL, None, True),
    ("owner_said", VERIFIED, "msg_1", False),
    ("verified", VERIFIED, "obs_1", True),
    ("verified", OWNER_LABEL, "msg_1", True),
    ("verified", VERIFIED, None, False),
    ("verified", INFERRED, "obs_1", False),
    ("inferred", INFERRED, None, True),
    ("inferred", OWNER_LABEL, None, False),
    ("pending", INFERRED, None, True),
    ("pending", OWNER_LABEL, None, True),
])
def test_trust_per_provenance(provenance: str, label: Label, source_ref: str | None,
                              ok: bool) -> None:
    """每种出处要的可信度与证据：不合抛 ProvenanceViolation。"""
    draft = make(provenance=provenance, label=label, source_ref=source_ref)
    if ok:
        check_draft(draft, subject_kind="person")
    else:
        with pytest.raises(ProvenanceViolation):
            check_draft(draft, subject_kind="person")


def test_unknown_provenance_and_source_kind() -> None:
    """不认识的出处或来源种类抛请求错误；conversation 与 import 都认。"""
    with pytest.raises(InvalidRequestError):
        check_draft(bypass(make(), provenance="rumor"), subject_kind="person")
    with pytest.raises(InvalidRequestError):
        check_draft(make(source_kind="email"), subject_kind="person")
    for kind in ("owner_message", "conversation", "form", "observation", "inference", "import"):
        check_draft(make(source_kind=kind), subject_kind="person")


@pytest.mark.parametrize("value", ["", "   ", "字" * 2001])
def test_bad_value(value: str) -> None:
    """值为空、全是空白、超过 2000 字都抛请求错误。"""
    with pytest.raises(InvalidRequestError):
        check_draft(make(value=value), subject_kind="person")


def test_value_at_limit() -> None:
    """2000 字恰好通过。"""
    check_draft(make(value="字" * 2000), subject_kind="person")


@pytest.mark.parametrize("confidence", [-0.1, 1.01, float("nan")])
def test_bad_confidence(confidence: float) -> None:
    """置信度不在 [0, 1] 抛请求错误。"""
    with pytest.raises(InvalidRequestError):
        check_draft(make(confidence=confidence), subject_kind="person")


def test_valid_period() -> None:
    """valid_from 晚于 valid_to 或时间不带时区都抛请求错误；相等与单边都通过。"""
    check_draft(make(valid_from=T0, valid_to=T0), subject_kind="person")
    check_draft(make(valid_from=T0), subject_kind="person")
    with pytest.raises(InvalidRequestError):
        check_draft(make(valid_from=T0, valid_to=T0 - timedelta(days=1)), subject_kind="person")
    with pytest.raises(InvalidRequestError):
        check_draft(make(valid_from=datetime(2026, 12, 1)), subject_kind="person")  # noqa: DTZ001
    with pytest.raises(InvalidRequestError):
        check_draft(make(valid_to=datetime(2026, 12, 1)), subject_kind="person")  # noqa: DTZ001


def test_unknown_predicate() -> None:
    """谓词不认识抛 UnknownPredicate。"""
    with pytest.raises(UnknownPredicate):
        check_draft(make(predicate="likes"), subject_kind="person")


def test_preference_only_for_self() -> None:
    """偏好的主语必须是主人自己。"""
    check_draft(make(predicate="pref.briefing"), subject_kind="self")
    with pytest.raises(InvalidRequestError):
        check_draft(make(predicate="prefers"), subject_kind="person")


def test_preference_applies_to() -> None:
    """偏好的 applies_to 只能缺省或主人自己的地盘；别的抛 PreferenceIsGrant。"""
    check_draft(make(predicate="prefers", applies_to=EffectClass.OWNER_DOMAIN),
                subject_kind="self")
    for effect in (EffectClass.OUTWARD, EffectClass.MONEY, EffectClass.APPROVAL):
        with pytest.raises(PreferenceIsGrant):
            check_draft(make(predicate="pref.ask", applies_to=effect), subject_kind="self")


def test_non_preference_applies_to() -> None:
    """不是偏好却带 applies_to 抛请求错误（但不是 PreferenceIsGrant）。"""
    with pytest.raises(InvalidRequestError) as info:
        check_draft(make(applies_to=EffectClass.OWNER_DOMAIN), subject_kind="person")
    assert not isinstance(info.value, PreferenceIsGrant)


def test_effective_label_only_raises() -> None:
    """敏感谓词、主语不是主人自己：至少 private；本来更高的不降；主人自己的不动。"""
    assert effective_label(OWNER_LABEL, "health", "person").sensitivity == "private"
    assert effective_label(OWNER_LABEL, "contact.address", "organization").sensitivity == "private"
    secret = replace(OWNER_LABEL, sensitivity="secret")
    assert effective_label(secret, "health", "person") == secret
    assert effective_label(OWNER_LABEL, "health", "self") == OWNER_LABEL
    assert effective_label(OWNER_LABEL, "title", "person") == OWNER_LABEL
    raised = effective_label(EXTERNAL_LABEL, "family", "person")
    assert raised.trust == "external" and raised.compartment == EXTERNAL_LABEL.compartment


def record(asr_id: str, provenance: str, recorded_at: datetime) -> AssertionRecord:
    """造一条只用于排序的断言。"""
    rev = Revision(id=f"rev_{asr_id}", assertion_id=asr_id, subject_id="ent_1",
                   predicate="title", value="v", provenance=provenance,  # type: ignore[arg-type]
                   source_kind="form", source_ref=None, confidence=1.0, valid_from=None,
                   valid_to=None, recorded_at=recorded_at, applies_to=None, label=OWNER_LABEL)
    return AssertionRecord(id=asr_id, state="active", current=rev, is_preference=False,
                           undo_ids=(), batch_id=None, created_at=recorded_at)


def test_sort_key() -> None:
    """按出处（主人说的、已证实、待核实、推演）排，同出处新的在前，再按 id。"""
    assert PROVENANCE_RANK == {"owner_said": 0, "verified": 1, "pending": 2, "inferred": 3}
    later = T0 + timedelta(hours=1)
    items = [record("asr_e", "inferred", later), record("asr_d", "pending", T0),
             record("asr_c", "verified", T0), record("asr_b", "owner_said", T0),
             record("asr_a", "owner_said", later), record("asr_0", "owner_said", T0)]
    assert [a.id for a in sorted(items, key=sort_key)] == [
        "asr_a", "asr_0", "asr_b", "asr_c", "asr_d", "asr_e"]
