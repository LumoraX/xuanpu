"""同一份拟稿并发发送只发一次（全分支评审 #2）：发之前以比较并设置占住拟稿，输家不发。

记账按幂等键去重，两次发送的键不同就挡不住；所以处理函数在调发送端口之前先在拟稿上记下占住它的
幂等键（按文档版本比较并设置），没占到的、看到已被占住的一律不发。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import anyio
import pytest

from server.contexts.outbound.domain.draft import DraftConflict, claim, discard, edit
from server.kernel.scope import OWNER_LABEL
from tests.server.outbound.rig import OWNER, Rig

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult

BODY = "老张，我晚十分钟到。"
NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)


def _hold_first(rig: Rig) -> tuple[anyio.Event, anyio.Event]:
    """让第一次发送停在发送端口里（进了端口 ``entered``，等 ``release`` 才真发）；之后的直接发。"""
    sender = rig.directory.message_sender
    inner = sender.send
    entered, release = anyio.Event(), anyio.Event()
    calls: list[int] = []

    async def held(scope: Any, message: Any, *, idempotency_key: str) -> Any:
        """第一次等放行。"""
        calls.append(1)
        if len(calls) == 1:
            entered.set()
            await release.wait()
        return await inner(scope, message, idempotency_key=idempotency_key)

    sender.send = held  # type: ignore[method-assign]
    return entered, release


async def test_second_send_while_first_in_flight_refused() -> None:
    """第一次正在发时第二次（不同幂等键）来发同一份稿：第二次不发，总共发出 1 条。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY)
    entered, release = _hold_first(rig)
    results: list[CommandResult] = []

    async def first() -> None:
        """第一次发送。"""
        results.append(await rig.butler_send(draft_id, key="k-1", pump=False))

    async with anyio.create_task_group() as tg:
        tg.start_soon(first)
        await entered.wait()
        second = await rig.butler_send(draft_id, key="k-2", pump=False)
        release.set()
    assert not second.ok and "正在发" in (second.reason or "")
    assert [r.ok for r in results] == [True]
    assert len(rig.directory.message_sender.sent) == 1
    assert (await rig.stored_draft(draft_id)).state == "sent"


async def test_racing_sends_both_past_gate_one_goes_out() -> None:
    """两次发送同时过闸、同时进处理函数：比较并设置只让一个占住，发出 1 条。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY)
    results: list[CommandResult] = []

    async def go(key: str) -> None:
        """一次发送。"""
        results.append(await rig.butler_send(draft_id, key=key, pump=False))

    async with anyio.create_task_group() as tg:
        tg.start_soon(go, "k-a")
        tg.start_soon(go, "k-b")
    assert sorted(r.ok for r in results) == [False, True]
    assert len(rig.directory.message_sender.sent) == 1


async def test_edit_and_discard_refused_while_sending() -> None:
    """正在发的稿：改稿、丢稿都 409（发完的内容不会和拟稿对不上）。"""
    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY)
    entered, release = _hold_first(rig)
    async with anyio.create_task_group() as tg:
        tg.start_soon(rig.butler_send, draft_id)
        await entered.wait()
        with pytest.raises(DraftConflict):
            await rig.bus.dispatch(OWNER, "outbound.edit_draft", {
                "draft_id": draft_id, "expected_version": 1, "body": "改了"})
        with pytest.raises(DraftConflict):
            await rig.bus.dispatch(OWNER, "outbound.discard_draft", {"draft_id": draft_id})
        release.set()
    assert [m.text for m in rig.directory.message_sender.sent] == [BODY]


async def test_claim_domain_rules() -> None:
    """领域：只能占一次；占住后改不了、丢不了。"""
    rig = Rig()
    draft_id = await rig.draft(BODY)
    d = await rig.stored_draft(draft_id)
    held = claim(d, "k-1", now=NOW)
    assert held.sending_key == "k-1" and held.state == "draft"
    with pytest.raises(DraftConflict):
        claim(held, "k-2", now=NOW)
    with pytest.raises(DraftConflict):
        edit(held, expected_version=1, by="owner", changes={"body": "x"}, label=OWNER_LABEL,
             now=NOW, limits=rig.ports.limits())
    with pytest.raises(DraftConflict):
        discard(held, now=NOW)




async def test_lost_compare_and_set_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """读到拟稿之后、写回占住之前另一路先写了（存储报版本冲突）：这一路不发。"""
    from server.contexts.outbound.adapters.documents import OutboundDocuments
    from server.kernel.storage.ports import VersionConflict

    rig = Rig(vouch=True)
    draft_id = await rig.draft(BODY)
    real_put = OutboundDocuments.put_draft

    async def rival_won(self: Any, scope: Any, draft: Any, *, expected: Any) -> Any:
        """这一路写回占住时，存储里的版本已被另一路推进。"""
        if draft.sending_key == "k-me":
            raise VersionConflict("另一路先占住了")
        return await real_put(self, scope, draft, expected=expected)

    monkeypatch.setattr(OutboundDocuments, "put_draft", rival_won)
    result = await rig.butler_send(draft_id, key="k-me", pump=False)
    assert not result.ok and "正在发" in (result.reason or "")
    assert rig.directory.message_sender.sent == []
