"""委托的命令与表单：手动兜底的收掉与重新打开，带 30 天撤回。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.steward.commission.api import Blocker, CommissionStep
from server.contexts.steward.commission.application.commands import (
    commission_commands,
    commission_view,
)
from server.contexts.steward.commission.application.service import CommissionService
from server.kernel.commands import InMemoryCommandBus
from server.kernel.gate.ports import EffectClass
from server.kernel.storage.memory import MemoryStorage
from server.kernel.workflow.scheduler import DurableScheduler
from tests.fakes.gate import FakeUndo, TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for

A = scope_for("own_a")
T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)


class _Env:
    """一套装配：服务、命令总线、假撤回登记处。"""

    def __init__(self) -> None:
        """接线并登记命令与查询。"""
        storage = MemoryStorage()
        self.clock = FakeClock(T0)
        sched = DurableScheduler(storage, issuer=FakeScopeIssuer(), now=lambda: self.clock.now)
        self.service = CommissionService(storage, sched, now=lambda: self.clock.now)
        self.bus = InMemoryCommandBus(TableGate(FakeBudget()))
        self.undo = FakeUndo(self.clock, self.bus)
        commands, queries = commission_commands(lambda: self.service, lambda: self.undo)
        for c in commands:
            self.bus.register(c)
        for q in queries:
            self.bus.register_query(q)
        self.commands = commands


def test_close_has_form_and_owner_domain() -> None:
    """收掉命令在「事务」栏有表单，效应是主人地盘里的改动。"""
    env = _Env()
    forms = {f.command: f for f in env.bus.forms("zh")}
    assert forms["steward.close_commission"].section == "matters"
    assert forms["steward.close_commission"].list_query == "steward.open_commissions"
    assert "steward.reopen_commission" in forms
    spec = next(c for c in env.commands if c.name == "steward.close_commission")
    assert spec.effect is EffectClass.OWNER_DOMAIN
    assert spec.change == "modify"


@pytest.mark.anyio
async def test_close_returns_30_day_undo_and_undo_restores() -> None:
    """收掉交回 30 天撤回；撤回后回到 blocked，卡点还在。"""
    env = _Env()
    c = await env.service.open(A, "订机票", source_message_id="m1")
    await env.service.advance(A, c.id, CommissionStep("dispatched", "派了"))
    await env.service.block(A, c.id, Blocker("缺证件", ("换日期",), "护照号"))
    result = await env.bus.dispatch(A, "steward.close_commission", {"commission_id": c.id})
    assert result.ok and result.undo is not None
    assert result.undo.expires_at - env.clock.now == timedelta(days=30)
    assert (await env.service.get(A, c.id)).state == "closed"  # type: ignore[union-attr]
    undone = await env.undo.undo(A, result.undo.undo_id)
    assert undone.ok
    back = await env.service.get(A, c.id)
    assert back is not None and back.state == "blocked" and back.blocker is not None


@pytest.mark.anyio
async def test_reopen_undo_closes_with_previous_outcome() -> None:
    """重新打开的撤回是带原结局的收掉。"""
    env = _Env()
    c = await env.service.open(A, "订机票", source_message_id="m1")
    await env.service.close(A, c.id, "不用了")
    result = await env.bus.dispatch(A, "steward.reopen_commission", {"commission_id": c.id})
    assert result.ok and result.undo is not None
    assert (await env.service.get(A, c.id)).state == "opened"  # type: ignore[union-attr]
    entry = env.undo.entries[result.undo.undo_id]
    assert entry.command == "steward.close_commission"
    assert entry.inverse == {"commission_id": c.id, "outcome": "不用了"}
    assert (await env.undo.undo(A, result.undo.undo_id)).ok
    closed = await env.service.get(A, c.id)
    assert closed is not None and closed.state == "closed" and closed.outcome == "不用了"


@pytest.mark.anyio
async def test_close_unknown_is_not_ok() -> None:
    """没有的委托：不成，给理由。"""
    env = _Env()
    result = await env.bus.dispatch(A, "steward.close_commission", {"commission_id": "cm_x"})
    assert result.ok is False and result.reason


@pytest.mark.anyio
async def test_reopen_open_commission_is_not_ok() -> None:
    """没收口的委托不能重开：冲突变成不成。"""
    env = _Env()
    c = await env.service.open(A, "订机票", source_message_id="m1")
    result = await env.bus.dispatch(A, "steward.reopen_commission", {"commission_id": c.id})
    assert result.ok is False and result.reason


@pytest.mark.anyio
async def test_open_commissions_query() -> None:
    """查询只列没收口的，时间是 ISO 字符串。"""
    env = _Env()
    c1 = await env.service.open(A, "甲", source_message_id="m1")
    c2 = await env.service.open(A, "乙", source_message_id="m2")
    await env.service.close(A, c2.id, "好了")
    out = await env.bus.query(A, "steward.open_commissions", {})
    assert [i["id"] for i in out["items"]] == [c1.id]
    item = out["items"][0]
    assert item["opened_at"] == T0.isoformat()
    assert item["last_step"] is None and item["blocker"] is None
    blocked = commission_view(await env.service.get(A, c1.id))  # type: ignore[arg-type]
    assert blocked["state"] == "opened"
