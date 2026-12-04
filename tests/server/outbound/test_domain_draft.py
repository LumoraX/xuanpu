"""拟稿聚合 ``OutboundDraft``（N1 稿第 5.2 节）：上限、状态机、改稿版本、标签只增不减。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.outbound.domain.draft import (
    DraftConflict,
    DraftLimits,
    DraftRecipient,
    InviteSpec,
    OutboundDraft,
    back_to_draft,
    discard,
    edit,
    mark_failed,
    mark_pending,
    mark_sent,
    new_draft,
    sent_record_id,
    strictest,
)
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Compartment, Label

T = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
ZHANG = DraftRecipient("fake.contact:1", "老张", "张伟")
LIMITS = DraftLimits()


def _draft(**kw: object) -> OutboundDraft:
    """一份消息拟稿；``kw`` 覆盖 ``new_draft`` 的参数。"""
    args: dict[str, object] = {
        "draft_id": "drf_1", "channel": "message", "to": (ZHANG,), "cc": (),
        "subject": None, "body": "老张，我晚十分钟到。", "invite": None, "in_reply_to": None,
        "deadline": None, "locale": "zh", "origin": "owner_said", "source_message_id": None,
        "label": OWNER_LABEL, "now": T, "limits": LIMITS}
    args.update(kw)
    return new_draft(**args)  # type: ignore[arg-type]


def test_new_draft_fields() -> None:
    """新稿：版本 1、状态 draft、回应条目等于 in_reply_to、没人改过。"""
    d = _draft(channel="mail", subject="周会", in_reply_to="m_9")
    assert (d.version, d.state, d.answers, d.edited_by, d.decision_id) == (
        1, "draft", "m_9", None, None)
    assert (d.created_at, d.updated_at) == (T, T)


@pytest.mark.parametrize(("kw", "match"), [
    ({"to": ()}, "收件人"),
    ({"channel": "mail", "to": tuple(DraftRecipient(f"c:{i}", "x", "x") for i in range(15)),
      "cc": tuple(DraftRecipient(f"d:{i}", "y", "y") for i in range(6))}, "20"),
    ({"channel": "mail", "subject": "主" * 201}, "主题"),
    ({"body": "字" * 20_001}, "正文"),
    ({"body": "   "}, "正文"),
    ({"to": (ZHANG, ZHANG)}, "消息"),
    ({"cc": (ZHANG,)}, "消息"),
    ({"channel": "invite", "subject": "周会", "body": "",
      "invite": InviteSpec("周会", T, T + timedelta(minutes=10))}, "15 分钟"),
    ({"channel": "invite", "subject": "周会", "body": "",
      "invite": InviteSpec("周会", T, T + timedelta(hours=12, minutes=1))}, "12 小时"),
    ({"channel": "invite", "subject": "周会", "body": ""}, "起止"),
    ({"invite": InviteSpec("周会", T, T + timedelta(hours=1))}, "邀请"),
])
def test_limits(kw: dict[str, object], match: str) -> None:
    """上限与形状不对抛 ``InvalidRequestError``，说清哪一项。"""
    with pytest.raises(InvalidRequestError, match=match):
        _draft(**kw)


def test_invite_title_follows_subject() -> None:
    """邀请稿：标题即主题，时长 15 分钟到 12 小时都收。"""
    d = _draft(channel="invite", subject="周会", body="",
               invite=InviteSpec("周会", T, T + timedelta(minutes=15)))
    assert d.invite is not None and d.invite.title == "周会"
    _draft(channel="invite", subject="周会", body="",
           invite=InviteSpec("周会", T, T + timedelta(hours=12)))


def test_state_machine() -> None:
    """合法迁移：draft→pending→draft→pending→sent；终态之后再迁移是冲突（code=draft_conflict）。"""
    d = _draft()
    p = mark_pending(d, "dec_1", wait_until=T + timedelta(hours=2), now=T)
    assert (p.state, p.decision_id, p.wait_until) == ("pending", "dec_1", T + timedelta(hours=2))
    b = back_to_draft(p, now=T)
    assert (b.state, b.decision_id, b.wait_until, b.superseded) == ("draft", None, None, ("dec_1",))
    s = mark_sent(mark_pending(b, "dec_2", wait_until=None, now=T), sent_id="snt_1",
                  sign_as="owner", now=T)
    assert (s.state, s.sent_id, s.sign_as, s.decision_id) == ("sent", "snt_1", "owner", "dec_2")
    with pytest.raises(DraftConflict) as err:
        discard(s, now=T)
    assert err.value.code == "draft_conflict" and isinstance(err.value, ConflictError)
    with pytest.raises(DraftConflict):
        back_to_draft(d, now=T)
    assert mark_failed(d, now=T).state == "failed"
    assert discard(p, now=T).state == "discarded"
    assert discard(d, now=T).state == "discarded"


def test_owner_edits_pending_keeps_decision() -> None:
    """主人改在等的稿：版本加一，判定不动、仍在等。"""
    p = mark_pending(_draft(), "dec_1", wait_until=None, now=T)
    e = edit(p, expected_version=1, by="owner", changes={"body": "老张，我晚十五分钟到。"},
             label=OWNER_LABEL, now=T + timedelta(minutes=1), limits=LIMITS)
    assert (e.version, e.state, e.decision_id, e.body, e.edited_by) == (
        2, "pending", "dec_1", "老张，我晚十五分钟到。", "owner")
    assert e.updated_at == T + timedelta(minutes=1)


def test_butler_edits_pending_goes_back_to_draft() -> None:
    """管家改在等的稿：回到 draft，判定作废记进 superseded（调用方先 withdraw）。"""
    p = mark_pending(_draft(), "dec_1", wait_until=T, now=T)
    e = edit(p, expected_version=1, by="butler", changes={"body": "老张，我晚一会儿。"},
             label=OWNER_LABEL, now=T, limits=LIMITS)
    assert (e.version, e.state, e.decision_id, e.wait_until, e.superseded) == (
        2, "draft", None, None, ("dec_1",))


def test_edit_conflicts() -> None:
    """版本不符、已发出、已丢的稿改不了；改出来超上限照样拒。"""
    d = _draft()
    with pytest.raises(DraftConflict, match="版本"):
        edit(d, expected_version=2, by="owner", changes={"body": "x"}, label=OWNER_LABEL,
             now=T, limits=LIMITS)
    sent = mark_sent(d, sent_id="snt_1", sign_as="owner", now=T)
    with pytest.raises(DraftConflict):
        edit(sent, expected_version=1, by="owner", changes={"body": "x"}, label=OWNER_LABEL,
             now=T, limits=LIMITS)
    with pytest.raises(InvalidRequestError):
        edit(d, expected_version=1, by="owner", changes={"body": "字" * 20_001},
             label=OWNER_LABEL, now=T, limits=LIMITS)
    with pytest.raises(InvalidRequestError, match="改不了"):
        edit(d, expected_version=1, by="owner", changes={"channel": "mail"},
             label=OWNER_LABEL, now=T, limits=LIMITS)


def test_label_only_gets_stricter() -> None:
    """标签取最严的，只增不减：外来改过一次就一直是外来。"""
    d = _draft()
    e1 = edit(d, expected_version=1, by="butler", changes={"body": "a。"}, label=EXTERNAL_LABEL,
              now=T, limits=LIMITS)
    e2 = edit(e1, expected_version=2, by="owner", changes={"body": "b。"}, label=OWNER_LABEL,
              now=T, limits=LIMITS)
    assert e2.label.trust == "external"
    secret = Label(Compartment.private(), "verified", "secret")
    assert strictest((OWNER_LABEL, secret)) == Label(Compartment.private(), "verified", "secret")
    assert strictest((secret, EXTERNAL_LABEL)) == Label(Compartment.private(), "external",
                                                        "secret")


def test_sent_record_id_stable() -> None:
    """已发记录号由幂等键导出：同键同号、``snt_`` 加 26 位。"""
    a, b = sent_record_id("k1"), sent_record_id("k1")
    assert a == b and a.startswith("snt_") and len(a) == 4 + 26
    assert sent_record_id("k2") != a


def test_replace_keeps_frozen() -> None:
    """拟稿是冻结值：改只能经函数产生新值。"""
    d = _draft()
    with pytest.raises(AttributeError):
        d.body = "x"  # type: ignore[misc]
    assert replace(d, body="x").body == "x"
