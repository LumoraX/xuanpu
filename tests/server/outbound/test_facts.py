"""拟稿 → ``GateFacts``（N1 稿第 5.3 节）：对方、内容不含署名与空串、期限、带着的标签、三种拒绝。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.outbound.domain.draft import (
    DraftLimits,
    DraftRecipient,
    InviteSpec,
    OutboundDraft,
    mark_pending,
    new_draft,
)
from server.contexts.outbound.domain.facts import (
    cancel_facts,
    check_sendable,
    draft_facts,
    invitation_facts,
)
from server.contexts.outbound.domain.invitation import observe
from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import Counterparty
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL

T = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
ZHANG = DraftRecipient("fake.contact:1", "老张", "张伟")
LI = DraftRecipient("fake.contact:2", "李总", "李强")


def _draft(channel: str = "message", **kw: object) -> OutboundDraft:
    """一份拟稿。"""
    args: dict[str, object] = {
        "draft_id": "drf_1", "channel": channel, "to": (ZHANG,), "cc": (), "subject": None,
        "body": "老张，我晚十分钟到。", "invite": None, "in_reply_to": None, "deadline": None,
        "locale": "zh", "origin": "butler_drafted", "source_message_id": None,
        "label": OWNER_LABEL, "now": T, "limits": DraftLimits()}
    args.update(kw)
    return new_draft(**args)  # type: ignore[arg-type]


def test_message_facts() -> None:
    """消息：一个对方、只有正文（没有主题时不放空串）、渠道、拟稿号、带着拟稿的标签。"""
    f = draft_facts(_draft())
    assert f.counterparty == (Counterparty("fake.contact:1", "老张"),)
    assert f.content == ("老张，我晚十分钟到。",)
    assert (f.channel, f.draft_ref, f.answers, f.window, f.deadline, f.reply) == (
        "message", "drf_1", None, None, None, None)
    assert f.carried_labels == (OWNER_LABEL,)


def test_mail_facts_cc_and_reply() -> None:
    """邮件：收件人与抄送各一个对方；主题、正文两段；回复时 answers 是原邮件。"""
    d = _draft("mail", cc=(LI,), subject="周报", in_reply_to="m_7",
               deadline=T + timedelta(days=1), label=EXTERNAL_LABEL)
    f = draft_facts(d)
    assert [c.contact_id for c in f.counterparty] == ["fake.contact:1", "fake.contact:2"]
    assert f.content == ("周报", "老张，我晚十分钟到。")
    assert (f.answers, f.deadline) == ("m_7", T + timedelta(days=1))
    assert f.carried_labels == (EXTERNAL_LABEL,)


def test_invite_facts() -> None:
    """邀请：内容是标题、地点、备注里非空的；期限取开始时间；窗口是起止。"""
    invite = InviteSpec("周会", T + timedelta(days=1), T + timedelta(days=1, hours=1), "三楼")
    f = draft_facts(_draft("invite", subject="周会", body="", invite=invite))
    assert f.content == ("周会", "三楼")
    assert f.deadline == invite.start and f.window == (invite.start, invite.end)


def test_signature_never_in_content() -> None:
    """署名是代码加的，不在事实里：内容里不出现「的管家」。"""
    f = draft_facts(_draft("mail", subject="周报"))
    assert all("的管家" not in c for c in f.content)


def test_check_sendable() -> None:
    """三种拒绝：非主人没带拟稿、拟稿不在 draft（在等的说「已经在等你定」）、渠道不符。"""
    check_sendable(None, "message", owner=True)
    with pytest.raises(InvalidRequestError, match="拟稿"):
        check_sendable(None, "message", owner=False)
    pending = mark_pending(_draft(), "dec_1", wait_until=None, now=T)
    with pytest.raises(InvalidRequestError, match="已经在等你定"):
        check_sendable(pending, "message", owner=False)
    with pytest.raises(InvalidRequestError, match="渠道"):
        check_sendable(_draft(), "mail", owner=True)
    check_sendable(_draft(), "message", owner=False)


def _invitation(title: str = "Q4 预算评审") -> object:
    """一份等我回复的邀请。"""
    record, _ = observe(None, source_id="google", external_id="ev1", title=title,
                        start=T + timedelta(days=1), end=T + timedelta(days=1, hours=1),
                        organizer_id="fake.contact:3", organizer_name="周明",
                        my_response="needs_action", label=EXTERNAL_LABEL, now=T)
    return record


def test_invitation_facts() -> None:
    """回邀请：对方是组织者、答复、answers 是日程外部引用、附言只放主人给的、外来标签不带。"""
    inv = _invitation()
    f = invitation_facts(inv, response="accepted", said_as="老周", note=None)  # type: ignore[arg-type]
    assert f.counterparty == (Counterparty("fake.contact:3", "老周"),)
    assert (f.reply, f.content, f.answers, f.channel) == ("accepted", (), "ext:google:ev1",
                                                          "invite")
    assert f.window == (T + timedelta(days=1), T + timedelta(days=1, hours=1))
    assert f.deadline == T + timedelta(days=1) and f.carried_labels == ()
    noted = invitation_facts(inv, response="declined", said_as="老周", note="那天出差")  # type: ignore[arg-type]
    assert noted.content == ("那天出差",)


def test_invitation_note_with_external_title_refused() -> None:
    """附言里带邀请标题（外来文字）：钩子拒，事实里没有它。"""
    inv = _invitation()
    with pytest.raises(InvalidRequestError, match="外来"):
        invitation_facts(inv, response="accepted", said_as="老周",  # type: ignore[arg-type]
                         note="好的，Q4预算评审我去")


def test_invitation_without_organizer_has_no_counterparty() -> None:
    """认不出组织者：没有对方（主人亲手回照样 R10；授权与「主人说的」都对不上）。"""
    record, _ = observe(None, source_id="google", external_id="ev2", title="x",
                        start=T + timedelta(days=1), end=T + timedelta(days=1, hours=1),
                        organizer_id=None, organizer_name="?", my_response="needs_action",
                        label=EXTERNAL_LABEL, now=T)
    assert invitation_facts(record, response="accepted", said_as="老周", note=None
                            ).counterparty == ()


def test_cancel_facts() -> None:
    """撤回邀请：对方是参与人，没有内容，渠道 invite。"""
    invite = InviteSpec("周会", T + timedelta(days=1), T + timedelta(days=1, hours=1))
    f = cancel_facts(_draft("invite", subject="周会", body="", invite=invite))
    assert (f.content, f.channel, f.draft_ref) == ((), "invite", "drf_1")
    assert f.counterparty == (Counterparty("fake.contact:1", "老张"),)
