"""收到的邀请（N1 稿第 5.5 节）：首次 ``needs_action`` 的判定、能不能回、过期。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.outbound.domain.invitation import (
    TITLE_MAX,
    ReceivedInvitation,
    answers_ref,
    check_respondable,
    invitation_id,
    is_expired,
    mark_answered,
    mark_expired,
    observe,
)
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import EXTERNAL_LABEL

T = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
START, END = T + timedelta(days=1), T + timedelta(days=1, hours=1)


def _seen(existing: ReceivedInvitation | None, my_response: str | None,
          title: str = "周会") -> tuple[ReceivedInvitation, bool]:
    """看到一次这份邀请。"""
    return observe(existing, source_id="google", external_id="ev1", title=title, start=START,
                   end=END, organizer_id="fake.contact:3", organizer_name="周明",
                   my_response=my_response, label=EXTERNAL_LABEL, now=T)  # type: ignore[arg-type]


def test_first_needs_action_only_once() -> None:
    """第一次变成 needs_action 才算「看到」；再看一次不算；回过之后对方再要也不算。"""
    first, seen = _seen(None, "needs_action")
    assert seen and first.state == "needs_action" and first.id == invitation_id("google", "ev1")
    again, seen2 = _seen(first, "needs_action")
    assert not seen2 and again.state == "needs_action"
    accepted, seen3 = _seen(again, "accepted")
    assert not seen3 and accepted.state == "closed"
    back, seen4 = _seen(accepted, "needs_action")
    assert not seen4 and back.state == "needs_action"


def test_not_needs_action_first() -> None:
    """一开始就不是 needs_action（主人在别处回过）：不算看到，状态 closed。"""
    record, seen = _seen(None, "accepted")
    assert not seen and record.state == "closed"
    later, seen2 = _seen(record, "needs_action")
    assert seen2 and later.state == "needs_action"


def test_title_summarized() -> None:
    """标题只存 ≤ 200 字摘要。"""
    record, _ = _seen(None, "needs_action", title="长" * 500)
    assert len(record.title) == TITLE_MAX


def test_answered_keeps_state_on_rescan() -> None:
    """回过的邀请再扫一次：状态仍是 answered（来源可能还没同步）。"""
    record, _ = _seen(None, "needs_action")
    answered = mark_answered(record, response="accepted", basis="grant", grant_id="gr_1",
                             decision_id="dec_1", now=T)
    assert (answered.state, answered.answered_basis, answered.response) == (
        "answered", "grant", "accepted")
    rescanned, seen = _seen(answered, "needs_action")
    assert rescanned.state == "answered" and not seen


def test_respondable() -> None:
    """只能回在等、还没开始的。"""
    record, _ = _seen(None, "needs_action")
    check_respondable(record, now=T)
    with pytest.raises(InvalidRequestError, match="开始"):
        check_respondable(record, now=START)
    with pytest.raises(InvalidRequestError, match="不在等"):
        check_respondable(mark_answered(record, response="declined", basis="owner_said",
                                        grant_id=None, decision_id="dec_1", now=T), now=T)


def test_expiry() -> None:
    """开始了、被取消或从日历消失算过期；过期后状态 expired。"""
    record, _ = _seen(None, "needs_action")
    assert not is_expired(record, now=T, gone=False)
    assert is_expired(record, now=START, gone=False)
    assert is_expired(record, now=T, gone=True)
    assert mark_expired(record, now=T).state == "expired"
    assert answers_ref(record) == "ext:google:ev1"
