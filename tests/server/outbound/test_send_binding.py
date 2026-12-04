"""过闸绑定拟稿版本（全分支评审 #1）：主人批准的是哪一版，门后执行就只发那一版（或主人自己改出的）。

时序：管家发送 → R12 停在门前、判定 X → 本上下文的订阅还没处理 ``DecisionRequested``（拟稿还在
``draft``）时管家把 v1 改成 v2（不收回）→ 主人在卡上看着 v1 批准 X → 门后执行不得发出 v2。
"""

from __future__ import annotations

from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL
from tests.server.outbound.rig import BUTLER, OWNER, Rig

V1 = "老张，我这边晚十分钟，九点十分到。"
V2 = "老张，我不去了，改天再约。"


async def _waiting_unseen(rig: Rig) -> tuple[str, str]:
    """管家拟稿、发送停在门前，但不投递事件（订阅还没看到 ``DecisionRequested``）。"""
    draft_id = await rig.draft(V1)
    result = await rig.butler_send(draft_id, pump=False)
    assert result.waiting and result.decision_id is not None
    assert (await rig.stored_draft(draft_id)).state == "draft"
    return draft_id, result.decision_id


async def _butler_edit(rig: Rig, draft_id: str, version: int, body: str) -> None:
    """管家改稿。"""
    edited = await rig.bus.dispatch(BUTLER, "outbound.edit_draft", {
        "draft_id": draft_id, "expected_version": version, "body": body},
        labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED)
    assert edited.ok, edited.reason


async def test_butler_edit_before_request_event_not_sent() -> None:
    """改稿发生在 ``DecisionRequested`` 到达之前：批准后发出 0 条，判定作废，拟稿留在 draft。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _waiting_unseen(rig)
    await _butler_edit(rig, draft_id, 1, V2)
    await rig.approve(decision_id)
    assert rig.directory.message_sender.sent == []
    d = await rig.stored_draft(draft_id)
    assert (d.state, d.version, d.decision_id) == ("draft", 2, None)
    assert decision_id in d.superseded
    assert await rig.events("outbound.Sent") == []


async def test_butler_edit_then_approval_before_request_event() -> None:
    """拍板事件先于 ``DecisionRequested`` 到本上下文：照样不发；晚到的请求不把稿拉回 pending。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _waiting_unseen(rig)
    await _butler_edit(rig, draft_id, 1, V2)
    await rig.gate.resolve(OWNER, decision_id, approved=True)
    [made] = await rig.envelopes("governance.DecisionMade")
    await rig.runner.run_branch(made)
    assert rig.directory.message_sender.sent == []
    await rig.pump()
    d = await rig.stored_draft(draft_id)
    assert (d.state, d.decision_id) == ("draft", None) and decision_id in d.superseded
    assert rig.directory.message_sender.sent == []


async def test_owner_edit_before_request_event_sends_latest() -> None:
    """主人改的（稿第 5.2 节）：批准时发最新一版。"""
    rig = Rig(vouch=False)
    draft_id, decision_id = await _waiting_unseen(rig)
    edited = await rig.bus.dispatch(OWNER, "outbound.edit_draft", {
        "draft_id": draft_id, "expected_version": 1, "body": V2})
    assert edited.ok
    await rig.approve(decision_id)
    assert [m.text for m in rig.directory.message_sender.sent] == [V2]


async def test_butler_edit_before_send_then_send_new_version() -> None:
    """管家先改稿再发（没有在途的判定）：照常按新版本过闸、发出。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft("老张，我晚十分钟到。")
    await _butler_edit(rig, draft_id, 1, "老张，我晚十分钟到。")
    result = await rig.butler_send(draft_id)
    assert result.ok and len(rig.directory.message_sender.sent) == 1


async def test_send_with_stale_version_refused() -> None:
    """带的版本不是拟稿当前版本：不过闸，说清拟稿改过了。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft("老张，我晚十分钟到。")
    await _butler_edit(rig, draft_id, 1, "老张，我晚十分钟到。")
    result = await rig.butler_send(draft_id, version=1)
    assert not result.ok and "改过" in (result.reason or "")
    assert await rig.events("governance.GateDecided") == [] or all(
        p["action"] != "outbound.send_message"
        for p in await rig.events("governance.GateDecided"))
    assert rig.directory.message_sender.sent == []


async def test_butler_send_without_version_refused() -> None:
    """管家发送不带版本：不过闸（过闸必须绑定一版）。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft("老张，我晚十分钟到。")
    result = await rig.bus.dispatch(BUTLER, "outbound.send_message", {"draft_id": draft_id},
                                    labels=[OWNER_LABEL], origin=Origin.OWNER_SAID,
                                    evidence_ref="msg_1")
    assert not result.ok and "draft_version" in (result.reason or "")
    assert rig.directory.message_sender.sent == []
