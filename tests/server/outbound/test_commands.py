"""拟稿与发送命令（N1 稿第 5.2、5.3、5.7 节；验收 #2–#7、#9、#11）：真闸门 + 第二版总线 + 假渠道。"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

from server.contexts.outbound.application.commands import DraftNotFound
from server.contexts.outbound.domain.draft import DraftConflict
from server.kernel.errors import PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.server.outbound.rig import ADDRESSES, BUTLER, LI, OTHER, OWNER, PLAN, ZHANG, Rig

BODY = "老张，我晚十分钟到。"
OWN_WORDS_PLUS = "老张，我这边晚十分钟，九点十分到。"


async def _pending(rig: Rig, body: str = OWN_WORDS_PLUS) -> tuple[str, str]:
    """管家拟稿再发、核不过「主人说的」：停在门前；交回（拟稿号，判定号）。"""
    draft_id = await rig.draft(body)
    result = await rig.butler_send(draft_id)
    assert result.waiting and result.decision_id is not None
    return draft_id, result.decision_id


async def test_create_draft_owner_and_butler() -> None:
    """建稿：存号、称呼、名字（不存地址），版本 1，发 DraftCreated，交回撤回句柄（反向丢稿）。"""
    rig = Rig()
    result = await rig.bus.dispatch(BUTLER, "outbound.create_draft", {
        "channel": "mail", "to": [{"contact_id": ZHANG, "said_as": "老张"}],
        "cc": f"{LI}", "subject": "周报", "body": "本周进度见附表。"},
        labels=[OWNER_LABEL], origin=Origin.OWNER_SAID)
    assert result.ok and result.undo is not None
    d = await rig.stored_draft(result.data["draft_id"])
    assert [(r.contact_id, r.said_as, r.name) for r in d.to] == [(ZHANG, "老张", "张伟")]
    assert [(r.contact_id, r.said_as, r.name) for r in d.cc] == [(LI, "", "李强")]
    assert (d.version, d.state, d.origin, d.locale) == (1, "draft", "owner_said", "zh")
    created = await rig.events("outbound.DraftCreated")
    assert created == [{"draft_id": d.id, "channel": "mail", "recipient_ids": [ZHANG, LI],
                        "origin": "owner_said"}]
    undone = await rig.undo.undo(OWNER, result.undo.undo_id)
    assert undone.ok and (await rig.stored_draft(d.id)).state == "discarded"


async def test_create_draft_unknown_recipient_refused() -> None:
    """认不出的收件人：不建稿，理由里不回显号。"""
    rig = Rig()
    result = await rig.bus.dispatch(OWNER, "outbound.create_draft", {
        "channel": "message", "to": [{"contact_id": "fake.contact:99", "said_as": "王五"}],
        "body": "在吗"})
    assert not result.ok and "王五" in (result.reason or "")
    assert "fake.contact:99" not in (result.reason or "")
    assert await rig.events("outbound.DraftCreated") == []


async def test_r10_owner_said_sends_without_signature() -> None:
    """验收 #2：主人说清了 → R10 直发，不弹确认，正文末尾没有署名，署主人的名义。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY)
    result = await rig.butler_send(draft_id, on_silence="skip")
    assert result.ok and result.receipt_ref is not None
    sent = rig.directory.message_sender.sent
    assert len(sent) == 1 and sent[0].text == BODY and sent[0].signature == ""
    assert not sent[0].text.endswith("的管家")
    decided = [p for p in await rig.events("governance.GateDecided")
               if p["action"] == "outbound.send_message"]
    assert [(p["rule"], p.get("basis")) for p in decided] == [("R10", "owner_said")]
    assert await rig.events("governance.DecisionRequested") == []
    assert (await rig.stored_draft(draft_id)).state == "sent"
    [ev] = await rig.events("outbound.Sent")
    assert (ev["signed_as"], ev["basis"], ev["draft_id"], ev["recipient_ids"]) == (
        "owner", "owner_said", draft_id, [ZHANG])
    view = await rig.bus.query(OWNER, "outbound.sent", {})
    assert view["sent"][0]["to"] == ["张伟"] and view["sent"][0]["signed_as"] == "owner"


async def test_r12_butler_words_wait_with_draft_ref() -> None:
    """验收 #3：管家补了自己的话 → 降级、R12 停在门前；DecisionRequested 带 draft_ref，拟稿 pending。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    assert rig.directory.message_sender.sent == []
    [req] = await rig.events("governance.DecisionRequested")
    assert (req["draft_ref"], req["decision_id"]) == (draft_id, decision_id)
    decided = [p for p in await rig.events("governance.GateDecided")
               if p["action"] == "outbound.send_message"]
    assert [(p["rule"], p.get("claimed_origin")) for p in decided] == [("R12", "owner_said")]
    d = await rig.stored_draft(draft_id)
    assert (d.state, d.decision_id, d.wait_until) == ("pending", decision_id, PLAN.wait_until)
    again = await rig.bus.dispatch(BUTLER, "outbound.send_message", {"draft_id": draft_id},
                                   labels=[OWNER_LABEL], origin=Origin.OWNER_SAID,
                                   evidence_ref="msg_1")
    assert not again.ok and "已经在等你定" in (again.reason or "")


async def test_owner_edits_pending_then_approves_latest() -> None:
    """验收 #4：主人改在等的稿（1→2）再批准，发出的是第 2 版；拿旧版本再改是 409 draft_conflict。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    edited = await rig.bus.dispatch(OWNER, "outbound.edit_draft", {
        "draft_id": draft_id, "expected_version": 1, "body": "老张，我晚十五分钟到。"})
    assert edited.ok and edited.data["version"] == 2 and edited.data["state"] == "pending"
    await rig.approve(decision_id)
    sent = rig.directory.message_sender.sent
    assert [m.text for m in sent] == ["老张，我晚十五分钟到。"]
    assert sent[0].signature == ""  # 主人批准的 = owner_said，署主人的名义
    with pytest.raises(DraftConflict) as err:
        await rig.bus.dispatch(OWNER, "outbound.edit_draft", {
            "draft_id": draft_id, "expected_version": 1, "body": "x"})
    assert err.value.code == "draft_conflict" and err.value.status == 409


async def test_butler_edits_pending_withdraws() -> None:
    """验收 #5：管家改在等的稿 → 收回 1 次、拟稿回 draft、发出 0；拍板事件重放也发出 0。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    edited = await rig.bus.dispatch(BUTLER, "outbound.edit_draft", {
        "draft_id": draft_id, "expected_version": 1, "body": "老张，我晚一会儿到。"},
        labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED)
    assert edited.ok and edited.data["state"] == "draft"
    await rig.pump()
    withdrawn = await rig.events("governance.DecisionWithdrawn")
    assert [w["decision_id"] for w in withdrawn] == [decision_id]
    d = await rig.stored_draft(draft_id)
    assert (d.state, d.decision_id, d.superseded, d.edited_by) == (
        "draft", None, (decision_id,), "butler")
    [requested] = await rig.envelopes("governance.DecisionRequested")
    made = _approved_envelope(requested, decision_id, withdrawn[0]["deferral_ref"])
    await rig.deliver(made)
    assert rig.directory.message_sender.sent == []
    assert (await rig.stored_draft(draft_id)).state == "draft"


def _approved_envelope(like: object, decision_id: str, deferral_ref: str | None) -> object:
    """仿一条 ``DecisionMade(approved)``（测重放：被收回的判定主人拍不了板，只能伪造事件）。"""
    from dataclasses import replace

    return replace(like, event_id="evt_replay", type="governance.DecisionMade",  # type: ignore[type-var]
                   payload={"decision_id": decision_id, "resolution": "approved",
                            "deferral_ref": deferral_ref, "action": "outbound.send_message"})


async def test_tainted_turn_r12_no_wait_until() -> None:
    """验收 #6：同一轮碰过外来内容，正文全是主人原话也走 R12，不给 wait_until，不问久不回。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY, labels=(OWNER_LABEL, EXTERNAL_LABEL))
    result = await rig.butler_send(draft_id, labels=(OWNER_LABEL, EXTERNAL_LABEL),
                                   origin=Origin.BUTLER_DRAFTED, on_silence="do")
    assert result.waiting and "wait_until" not in result.data
    [decided] = [p for p in await rig.events("governance.GateDecided")
                 if p["action"] == "outbound.send_message"]
    assert decided["rule"] == "R12" and "wait_until" not in decided
    assert rig.silence.calls == []
    assert rig.directory.message_sender.sent == []


async def test_external_draft_carried_next_turn() -> None:
    """验收 #7：外来标签的拟稿在干净的下一轮由管家发 → R12、无 wait_until；主人亲手发 → R10。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY, labels=(EXTERNAL_LABEL,))
    result = await rig.butler_send(draft_id, labels=(OWNER_LABEL,), on_silence="do")
    assert result.waiting and "wait_until" not in result.data
    [decided] = [p for p in await rig.events("governance.GateDecided")
                 if p["action"] == "outbound.send_message"]
    assert (decided["rule"], decided["tainted"]) == ("R12", True)
    assert rig.silence.calls == []
    other = await rig.draft("老张，收到。", labels=(EXTERNAL_LABEL,))
    owner = await rig.bus.dispatch(OWNER, "outbound.send_message", {"draft_id": other})
    assert owner.ok and len(rig.directory.message_sender.sent) == 1


async def test_deferred_runs_once() -> None:
    """验收 #9 前半：拍板事件投递 3 次，发出恰 1 条，留痕一次 done。"""
    rig = Rig(vouch=False)
    _, decision_id = await _pending(rig)
    await rig.approve(decision_id)
    [made] = await rig.envelopes("governance.DecisionMade")
    await rig.deliver(made)
    await rig.deliver(made)
    assert len(rig.directory.message_sender.sent) == 1
    assert await rig.outcomes() == ["done"]
    [sent] = await rig.events("outbound.Sent")
    assert (sent["basis"], sent["signed_as"], sent["decision_id"]) == (
        "owner_said", "owner", decision_id)


async def test_unknown_after_send_not_resent() -> None:
    """验收 #9：发出去才抛错 → SendFailed(unknown)、留痕 unknown、拟稿 failed；同一幂等键再来被 R0 拒。"""
    rig = Rig(vouch=False)
    draft_id = await rig.draft(OWN_WORDS_PLUS)
    first = await rig.butler_send(draft_id, key="k-late")
    assert first.waiting and first.decision_id is not None
    rig.directory.message_sender.raise_after_send()
    with pytest.raises(TimeoutError):
        await rig.approve(first.decision_id)
    [failed] = await rig.events("outbound.SendFailed")
    assert (failed["outcome"], failed["error_code"]) == ("unknown", "TimeoutError")
    assert await rig.outcomes() == ["unknown"]
    assert (await rig.stored_draft(draft_id)).state == "failed"
    other = await rig.draft("老张，再说一次。")
    again = await rig.bus.dispatch(BUTLER, "outbound.send_message",
                                   {"draft_id": other, "draft_version": 1},
                                   labels=[OWNER_LABEL], origin=Origin.OWNER_SAID,
                                   evidence_ref="msg_1", idempotency_key="k-late")
    assert not again.ok and not again.waiting
    rules = [p["rule"] for p in await rig.events("governance.GateDecided")
             if p["action"] == "outbound.send_message"]
    assert rules[-1] == "R0"
    assert len(rig.directory.message_sender.sent) == 1


async def test_rejected_by_platform_fails() -> None:
    """验收 #9 后半：对方明确拒了 → SendFailed(failed)、留痕 failed、拟稿 failed，交回 ok=False。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY)
    rig.directory.message_sender.fail_next("blocked", retryable=False)
    result = await rig.butler_send(draft_id)
    assert not result.ok and result.data["error_code"] == "blocked"
    [failed] = await rig.events("outbound.SendFailed")
    assert (failed["outcome"], failed["error_code"]) == ("failed", "blocked")
    assert await rig.outcomes() == ["failed"]
    assert (await rig.stored_draft(draft_id)).state == "failed"


async def test_channel_not_connected_fails() -> None:
    """渠道没连：按明确失败处理（拟稿 failed，SendFailed 的短码是 channel_not_connected）。"""
    rig = Rig(vouch=True, connected=frozenset({"mail"}))
    draft_id = await rig.draft(BODY)
    result = await rig.butler_send(draft_id)
    assert not result.ok
    [failed] = await rig.events("outbound.SendFailed")
    assert failed["error_code"] == "channel_not_connected"


async def test_butler_without_draft_refused_owner_inline() -> None:
    """验收 #11：管家不带 draft_id → 不过闸；主人带整份内容 → 当场建稿 1 份并发出。"""
    rig = Rig()
    butler = await rig.bus.dispatch(BUTLER, "outbound.send_message", {
        "to": [{"contact_id": ZHANG, "said_as": "老张"}], "body": BODY},
        labels=[OWNER_LABEL], origin=Origin.OWNER_SAID, evidence_ref="msg_1")
    assert not butler.ok and "先拟稿" in (butler.reason or "")
    assert await rig.events("governance.GateDecided") == []
    owner = await rig.bus.dispatch(OWNER, "outbound.send_mail", {
        "to": ZHANG, "subject": "周报", "body": "见附表。"})
    assert owner.ok
    assert len(await rig.events("outbound.DraftCreated")) == 1
    [mail] = rig.directory.mail_sender.sent
    assert (mail.subject, mail.body, mail.signature) == ("周报", "见附表。", "")
    assert [r.address for r in mail.to] == ["zhang.wei@example.com"]


async def test_silence_rule_signs_unconfirmed() -> None:
    """久不回到点按说好的办：依据 silence_rule，署名逐字是「（陈明的管家代发，陈明还没有确认）」。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    await rig.clock.advance(timedelta(hours=24).total_seconds())
    await rig.gate.settle(BUTLER, decision_id, act=True, reason="你一天没回，按说好的发了")
    await rig.pump()
    [message] = rig.directory.message_sender.sent
    assert message.signature == "（陈明的管家代发，陈明还没有确认）"
    assert (await rig.stored_draft(draft_id)).sign_as == "butler_unconfirmed"


async def test_always_as_butler_setting() -> None:
    """主人设了一律以管家名义：主人说的也署「——陈明的管家」。"""
    rig = Rig(vouch=True)
    rig.outward.mode = "always_as_butler"
    draft_id = await rig.draft(BODY)
    await rig.butler_send(draft_id)
    assert rig.directory.message_sender.sent[0].signature == "——陈明的管家"


async def test_discard_owner_only_and_rejects_pending() -> None:
    """丢稿只许主人；丢在等的稿 = 以主人身份拒绝，门后执行作废、之后什么都不发。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    with pytest.raises(PermissionDeniedError):
        await rig.bus.dispatch(BUTLER, "outbound.discard_draft", {"draft_id": draft_id},
                               labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED)
    result = await rig.bus.dispatch(OWNER, "outbound.discard_draft", {"draft_id": draft_id})
    assert result.ok
    await rig.pump()
    made = await rig.events("governance.DecisionMade")
    assert [(m["decision_id"], m["resolution"]) for m in made] == [(decision_id, "rejected")]
    assert (await rig.stored_draft(draft_id)).state == "discarded"
    assert [d["by"] for d in await rig.events("outbound.DraftDiscarded")] == ["owner"]
    assert rig.directory.message_sender.sent == []


async def test_owner_rejects_means_discard() -> None:
    """主人在「等我」里拒绝 = 丢稿；管家不能拿同一份稿再要一次确认。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _pending(rig)
    await rig.approve(decision_id, approved=False)
    assert (await rig.stored_draft(draft_id)).state == "discarded"
    again = await rig.bus.dispatch(BUTLER, "outbound.send_message", {"draft_id": draft_id},
                                   labels=[OWNER_LABEL], origin=Origin.OWNER_SAID,
                                   evidence_ref="msg_1")
    assert not again.ok and not again.waiting


async def test_other_owner_cannot_see_draft() -> None:
    """主人隔离：别的主人读不到、改不了这份稿。"""
    rig = Rig()
    draft_id = await rig.draft(BODY)
    with pytest.raises(DraftNotFound):
        await rig.bus.dispatch(OTHER, "outbound.edit_draft", {
            "draft_id": draft_id, "expected_version": 1, "body": "x"})
    view = await rig.bus.query(OTHER, "outbound.drafts", {})
    assert view == {"drafts": []}


async def test_no_address_in_events_or_views() -> None:
    """事件载荷、拟稿与已发视图里搜不到收件地址（全面的检查在 Task 9）。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY)
    await rig.butler_send(draft_id)
    await rig.bus.dispatch(OWNER, "outbound.send_mail", {"to": f"{ZHANG},{LI}", "body": "x"})
    everything = json.dumps([e.payload for e in await rig.storage.read(OWNER, limit=500)],
                            ensure_ascii=False)
    everything += json.dumps([await rig.bus.query(OWNER, q, {}) for q in (
        "outbound.drafts", "outbound.sent")], ensure_ascii=False)
    assert rig.directory.mail_sender.sent  # 地址确实到了出口
    for address in ADDRESSES:
        assert address not in everything
