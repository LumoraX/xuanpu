"""回邀请与撤回邀请（N1 稿第 5.5、5.7 节；验收 #12 的处理函数部分、#15 的 ``cancel_invite``）。

「主人说的」核不核得过由 ``FakeOwnerWords(vouch=…)`` 控制（真规则的逐条期望在管家侧的契约测试里）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL
from tests.server.outbound.rig import BUTLER, OWNER, ZHANG, ZHOU, Rig, T

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.gate.ports import GateFacts
    from server.kernel.scope import Scope

SAID = {
    "老周那个会我去": "accepted",
    "老周那个会我不接受": "declined",
}
"""主人原话 → 按回复句形判出来的答复（与契约稿第 3.4 节第 3 条第 7 款的期望一致）。"""


def _vouch_by(said: str) -> object:
    """按主人这一句原话核：只有答复与原话判出来的一致才核得过（「我不去了」判不准，一律不核）。"""

    def vouch(scope: Scope, evidence_ref: str, facts: GateFacts) -> bool:
        """答复对得上原话才算主人说的。"""
        return SAID.get(said) == facts.reply

    return vouch


async def _respond(rig: Rig, inv_id: str, response: str, note: str | None = None
                   ) -> CommandResult:
    """管家替主人回邀请（带主人那条消息），然后投递。"""
    result = await rig.bus.dispatch(BUTLER, "outbound.respond_invite", {
        "invitation_id": inv_id, "response": response, "said_as": "老周", "note": note},
        labels=[OWNER_LABEL], origin=Origin.OWNER_SAID, evidence_ref="msg_1",
        on_silence="do")
    await rig.pump()
    return result


async def test_said_accept_r10() -> None:
    """「老周那个会我去」→ R10，回复 1 条 accepted，邀请记 answered、依据 owner_said。"""
    rig = Rig(vouch=_vouch_by("老周那个会我去"))  # type: ignore[arg-type]
    inv = await rig.invitation()
    result = await _respond(rig, inv.id, "accepted")
    assert result.ok
    [reply] = rig.directory.invite_responder.sent
    assert (reply.response, reply.source_id, reply.event_external_id, reply.note) == (
        "accepted", "google", "ev1", None)
    [answered] = await rig.events("outbound.InvitationAnswered")
    assert (answered["response"], answered["basis"], answered["invitation_id"]) == (
        "accepted", "owner_said", inv.id)
    view = await rig.bus.query(OWNER, "outbound.invitations", {"state": "answered"})
    assert view["invitations"][0]["answered_basis"] == "owner_said"
    [decided] = [p for p in await rig.events("governance.GateDecided")
                 if p["action"] == "outbound.respond_invite"]
    assert (decided["rule"], decided["answers"]) == ("R10", "ext:google:ev1")


async def test_said_negative_mismatch_r12_no_wait() -> None:
    """「我不接受」配 accepted → 核不过、R12、永远不给 wait_until（回应外来条目久不回不碰）。"""
    rig = Rig(vouch=_vouch_by("老周那个会我不接受"))  # type: ignore[arg-type]
    inv = await rig.invitation()
    result = await _respond(rig, inv.id, "accepted")
    assert result.waiting and "wait_until" not in result.data
    assert rig.directory.invite_responder.sent == []
    assert rig.silence.calls == []


async def test_unclear_words_r12() -> None:
    """「老周那个会我不去了」判不准：配 accepted 也一律不核、落 R12。"""
    rig = Rig(vouch=_vouch_by("老周那个会我不去了"))  # type: ignore[arg-type]
    inv = await rig.invitation()
    result = await _respond(rig, inv.id, "accepted")
    assert result.waiting and rig.directory.invite_responder.sent == []


async def test_said_decline_r10() -> None:
    """「我不接受」配 declined → R10，回复 1 条 declined。"""
    rig = Rig(vouch=_vouch_by("老周那个会我不接受"))  # type: ignore[arg-type]
    inv = await rig.invitation()
    result = await _respond(rig, inv.id, "declined")
    assert result.ok
    assert [r.response for r in rig.directory.invite_responder.sent] == ["declined"]


async def test_note_with_external_title_refused() -> None:
    """附言里放邀请标题：钩子拒，不过闸，事实里没有它。"""
    rig = Rig(vouch=True)
    inv = await rig.invitation(title="Q4 预算评审")
    result = await _respond(rig, inv.id, "accepted", note="Q4 预算评审我准时到")
    assert not result.ok and not result.waiting
    assert [p for p in await rig.events("governance.GateDecided")
            if p["action"] == "outbound.respond_invite"] == []
    assert rig.words.calls == []


async def test_grant_basis_signs_note() -> None:
    """凭授权回（依据 grant）：附言后接「——陈明的管家」；主人的名义不加。"""
    from server.contexts.outbound.application.inputs import RespondInvite
    from server.contexts.outbound.application.replies import respond_invite
    from server.kernel.commands import CommandContext

    rig = Rig()
    inv = await rig.invitation()
    ctx = CommandContext(labels=(), origin=Origin.BUTLER_DRAFTED, decision_id="dec_g",
                         idempotency_key=None, basis="grant", grant_id="gr_1")
    model = RespondInvite(invitation_id=inv.id, response="accepted", said_as="老周")
    result = await respond_invite(rig.ports, BUTLER, model, ctx)
    assert result.ok
    assert rig.directory.invite_responder.sent[0].note == "——陈明的管家"
    [answered] = await rig.events("outbound.InvitationAnswered")
    assert (answered["basis"], answered["grant_id"]) == ("grant", "gr_1")


async def test_started_invitation_not_respondable() -> None:
    """已开始的邀请：不过闸、不回。"""
    rig = Rig(vouch=True)
    inv = await rig.invitation(start=T - timedelta(minutes=5))
    result = await _respond(rig, inv.id, "accepted")
    assert not result.ok and "开始" in (result.reason or "")
    assert rig.directory.invite_responder.sent == []


async def _sent_invite(rig: Rig) -> str:
    """主人亲手发一份邀请（R10），交回拟稿号。"""
    result = await rig.bus.dispatch(OWNER, "outbound.send_invite", {
        "to": f"{ZHANG},{ZHOU}", "subject": "周会", "body": "议程见文档",
        "start": (T + timedelta(days=1)).isoformat(),
        "end": (T + timedelta(days=1, hours=1)).isoformat(), "location": "三楼"})
    assert result.ok, result.reason
    return str(result.data["draft_id"])


async def test_send_invite_shape() -> None:
    """发邀请：参与人是收件人与抄送，备注是正文，署名主人的名义为空。"""
    rig = Rig()
    await _sent_invite(rig)
    [invite] = rig.directory.invite_sender.sent
    assert (invite.title, invite.location, invite.notes, invite.signature) == (
        "周会", "三楼", "议程见文档", "")
    assert [a.contact_id for a in invite.attendees] == [ZHANG, ZHOU]


async def test_cancel_invite_owner_only() -> None:
    """验收 #15：管家调撤回不过闸、0 次取消；主人调 → 取消 1 次、InviteCancelled 1 条。"""
    rig = Rig()
    draft_id = await _sent_invite(rig)
    butler = await rig.bus.dispatch(BUTLER, "outbound.cancel_invite", {"draft_id": draft_id},
                                    labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED)
    assert not butler.ok and not butler.waiting
    assert rig.directory.invite_sender.cancelled == []
    assert [p for p in await rig.events("governance.GateDecided")
            if p["action"] == "outbound.cancel_invite"] == []
    owner = await rig.bus.dispatch(OWNER, "outbound.cancel_invite", {"draft_id": draft_id})
    assert owner.ok
    assert rig.directory.invite_sender.cancelled == ["fake.invite:1"]
    [cancelled] = await rig.events("outbound.InviteCancelled")
    assert cancelled["draft_id"] == draft_id
    again = await rig.bus.dispatch(OWNER, "outbound.cancel_invite", {"draft_id": draft_id})
    assert not again.ok and "已经撤回" in (again.reason or "")


async def test_mail_and_message_cannot_be_cancelled() -> None:
    """邮件、消息发出去就撤不回：撤回入口拒，SentView 里也没有撤回的键。"""
    rig = Rig()
    sent = await rig.bus.dispatch(OWNER, "outbound.send_message", {"to": ZHANG, "body": "到了"})
    assert sent.ok
    result = await rig.bus.dispatch(OWNER, "outbound.cancel_invite",
                                    {"draft_id": sent.data["draft_id"]})
    assert not result.ok and "撤不回" in (result.reason or "")
    view = await rig.bus.query(OWNER, "outbound.sent", {})
    assert set(view["sent"][0]) == {"id", "draft_id", "channel", "to", "sent_at", "basis",
                                    "grant_id", "signed_as", "receipt_ref"}


async def test_respond_unknown_marks_invitation_and_never_resends() -> None:
    """评审 #3：回复结果不明（超时、5xx）→ 邀请记 unknown 后原样上抛；同一邀请再派回复不过闸、不重发。"""
    rig = Rig(vouch=_vouch_by("老周那个会我去"))  # type: ignore[arg-type]
    inv = await rig.invitation()
    rig.directory.invite_responder.raise_after_send()
    with pytest.raises(TimeoutError):
        await _respond(rig, inv.id, "accepted")
    stored = await OutboundDocuments(rig.storage.documents).invitation(OWNER, inv.id)
    assert stored is not None
    assert (stored.value.state, stored.value.response) == ("unknown", "accepted")
    assert stored.value.decision_id is not None
    assert await rig.events("outbound.InvitationAnswered") == []
    again = await _respond(rig, inv.id, "accepted")
    assert not again.ok and "结果不明" in (again.reason or "")
    assert len(rig.directory.invite_responder.sent) == 1
    view = await rig.bus.query(OWNER, "outbound.invitations", {"state": "unknown"})
    assert [i["id"] for i in view["invitations"]] == [inv.id]


async def test_cancel_ledger_record_carries_draft_label() -> None:
    """评审 #6：撤回的记账记录用拟稿自己的标签（与发送记录一致），不总是主人的。"""
    from server.contexts.outbound.adapters.documents import SENT
    from server.contexts.outbound.adapters.ledger import LedgeredInviteSender, SendLedger
    from server.contexts.outbound.domain.draft import sent_record_id
    from server.kernel.scope import Label

    private = Label(OWNER_LABEL.compartment, OWNER_LABEL.trust, "private")
    rig = Rig()
    fake = rig.directory.invite_sender
    ledgered = LedgeredInviteSender(fake, SendLedger(storage=lambda: rig.storage,
                                                     clock=lambda: rig.clock.now))

    async def invites(scope: Scope) -> LedgeredInviteSender:
        """目录交出记过账的发邀请器（同生产的对外目录）。"""
        return ledgered

    rig.directory.invites = invites  # type: ignore[method-assign]
    draft_id = await rig.draft("议程见文档", channel="invite", labels=(private,),
                               subject="周会", start=(T + timedelta(days=1)).isoformat(),
                               end=(T + timedelta(days=1, hours=1)).isoformat())
    sent = await rig.bus.dispatch(OWNER, "outbound.send_invite", {"draft_id": draft_id})
    assert sent.ok, sent.reason
    draft = await rig.stored_draft(draft_id)
    assert draft.label != OWNER_LABEL
    cancelled = await rig.bus.dispatch(OWNER, "outbound.cancel_invite", {"draft_id": draft_id},
                                       idempotency_key="cancel-1")
    assert cancelled.ok, cancelled.reason
    doc = await rig.storage.documents.get(OWNER, SENT, sent_record_id("cancel-1"))
    assert doc is not None and doc.body["state"] == "done"
    assert doc.label == draft.label
