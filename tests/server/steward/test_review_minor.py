"""终审修正 7–10：成果卡重投不重复、待核实没记下要说、改资料半途回滚、头几天进度以管家写。"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.api.v2.conversation import ProfileBody, _put_profile
from server.contexts.steward.commission.api import CommissionStep
from server.contexts.steward.domain.messages import ResultCard
from server.contexts.steward.domain.wording import OUTSIDE_NOT_NOTED, OUTSIDE_UNAVAILABLE
from server.kernel.commands import CommandResult
from server.kernel.errors import ConflictError, InvalidRequestError, PlatformError
from server.kernel.gate.ports import UndoHandle
from tests.server.steward.harness import model_reply
from tests.server.steward.turn_rig import A, answer, emit, rig, turn, understand

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.scope import Scope

T0 = datetime(2026, 12, 2, tzinfo=UTC)


async def test_result_card_not_repeated_when_close_failed_once() -> None:
    """发了成果卡、收口时崩了，重投的 JobAccepted 不再出第二张卡。"""
    r = rig()
    r.w.events.on("workshop.JobAccepted", r.reports.on_job_accepted, name="steward.c")
    c = await r.w.commission.open(A, "做一份对比表", source_message_id="msg_0")
    await r.w.commission.advance(A, c.id, CommissionStep("dispatched", "派了", ref="job_1"))
    close = r.w.commission.close
    calls: list[int] = []

    async def flaky(scope: Scope, cid: str, outcome: str) -> Any:
        """第一次收口抛错（模拟崩在收口前）。"""
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("崩了")
        return await close(scope, cid, outcome)

    r.w.commission.close = flaky  # type: ignore[method-assign]
    payload = {"job_id": "job_1", "artifact_ids": ["art_1"], "checks_passed": ["sections"]}
    for _ in range(2):
        # 事件总线把处理器的错抛回来时，等同于这次投递失败、之后重投
        with contextlib.suppress(RuntimeError):
            await emit(r, A, "workshop.JobAccepted", payload, commission_id=c.id)
    cards = [card for m in await r.docs.recent(A, limit=20) for card in m.cards
             if isinstance(card, ResultCard)]
    assert len(cards) == 1
    assert len(calls) == 2
    assert (await r.w.commission.get(A, c.id)).state == "closed"  # type: ignore[union-attr]


async def test_outside_pending_not_recorded_is_said() -> None:
    """没法到外面查、又没能记成待核实：回复里照实说没记下。"""
    r = rig()

    async def broken(scope: Scope, draft: Any) -> Any:
        """记忆写不进。"""
        raise PlatformError("记忆坏了")

    r.w.memory.record = broken  # type: ignore[method-assign]
    out = await turn(r, "查一下X公司去年的营收", [
        model_reply(understand(needs_outside="owner_asked")),
        answer("我看看。"),
    ])
    assert OUTSIDE_UNAVAILABLE in out.reply.text
    assert OUTSIDE_NOT_NOTED in out.reply.text


class _Bus:
    """改资料用的假总线：名字办成、对外名义被拒。"""

    def __init__(self) -> None:
        """记下派过的命令。"""
        self.sent: list[str] = []

    async def dispatch(self, scope: Scope, name: str, payload: Mapping[str, Any],
                       **_: Any) -> CommandResult:
        """名字办成带撤回，对外名义被拒。"""
        self.sent.append(name)
        if name == "steward.set_butler_name":
            return CommandResult(ok=True, data={}, undo=UndoHandle("u_name", T0))
        return CommandResult(ok=False, data={}, reason="被拒了")

    async def query(self, scope: Scope, name: str, params: Mapping[str, Any]) -> Any:
        """不该走到。"""
        raise AssertionError("办不成时不读资料")


class _Undo:
    """记下撤回了哪些句柄。"""

    def __init__(self) -> None:
        """空的。"""
        self.undone: list[str] = []

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """撤回成功。"""
        self.undone.append(undo_id)
        return CommandResult(ok=True, data={})


async def test_profile_partial_failure_rolls_back_name() -> None:
    """名字改成了、对外名义被拒：先撤回名字再回 409，不留下拿不到句柄的半截改动。"""
    bus, undo = _Bus(), _Undo()
    with pytest.raises(ConflictError):
        await _put_profile(bus, undo, A, ProfileBody(name="阿福",  # type: ignore[arg-type]
                                                     outward_mode="always_as_butler"))
    assert bus.sent == ["steward.set_butler_name", "steward.set_outward_name"]
    assert undo.undone == ["u_name"]


async def test_profile_inputs_validated_before_any_command() -> None:
    """名字不合格（超过 20 字）：一条命令都不派，直接 400。"""
    bus, undo = _Bus(), _Undo()
    with pytest.raises(InvalidRequestError):
        await _put_profile(bus, undo, A, ProfileBody(name="名" * 21,  # type: ignore[arg-type]
                                                     outward_mode="always_as_butler"))
    assert bus.sent == []


async def test_onboarding_progress_written_as_butler() -> None:
    """头几天的进度（开始、问过哪题）在一轮里以管家执行者写，不用主人的身份。"""
    r = rig()
    actors: list[str] = []
    put = r.docs.put_profile

    async def spy(scope: Scope, p: Any, **kw: Any) -> Any:
        """记下写档案的执行者。"""
        actors.append(scope.actor.kind)
        return await put(scope, p, **kw)

    r.docs.put_profile = spy  # type: ignore[method-assign]
    await r.souls.ensure_onboarding_started(A)
    await r.souls.mark_asked(A, "work")
    assert actors == ["butler", "butler"]
