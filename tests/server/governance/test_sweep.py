"""每日清理：下一个清理时点、过期撤回快照的清理、判定的保留、幂等排期。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.adapters.documents import (
    DECISIONS,
    RECORDS,
    UNDOS,
    GovernanceDocuments,
)
from server.contexts.governance.application.handlers import SWEEP_TOPIC, Sweeper, next_sweep_at
from server.contexts.governance.application.undo_service import GovernedUndo
from server.contexts.governance.domain.models import Decision, UndoEntry
from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.memory import InMemoryEventBus
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL, Actor, OwnerId
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    import pytest

A = scope_for("own_a")
START = datetime(2026, 12, 1, 9, tzinfo=UTC)
DOCS = GovernanceDocuments()


def test_next_sweep_at() -> None:
    """主人当地的下一个 3 点；正好 3 点整给第二天。"""
    got = next_sweep_at(datetime(2026, 12, 1, 18, 59, tzinfo=UTC), "Asia/Shanghai", 3)
    assert got.isoformat() == "2026-12-02T03:00:00+08:00"
    exact = next_sweep_at(datetime(2026, 12, 1, 19, 0, tzinfo=UTC), "Asia/Shanghai", 3)
    assert exact.isoformat() == "2026-12-03T03:00:00+08:00"


class Env:
    """时钟、存储、调度、事件总线与清理器。"""

    def __init__(self) -> None:
        """接线。"""
        self.clock = FakeClock(START)
        self.storage = MemoryStorage(clock=lambda: self.clock.now)
        self.issuer = FakeScopeIssuer()
        self.scheduler = FakeScheduler(self.clock, self.storage, issuer=self.issuer)
        self.bus = InMemoryEventBus(self.storage, issuer=self.issuer)
        profiles = FakeOwnerProfiles()
        self.sweeper = Sweeper(
            storage=lambda: self.storage, issuer=lambda: self.issuer,
            scheduler=lambda: self.scheduler, profiles=lambda: profiles,
            clock=lambda: self.clock.now)
        self.bus.on("workflow.TimerFired", self.sweeper.on_timer, name="governance.sweep")


def _decision(id: str, created: datetime, **kw: Any) -> Decision:
    """造一条判定。"""
    base: dict[str, Any] = {
        "id": id, "effect": "owner_domain", "action": "note.create", "target": None,
        "origin": Origin.OWNER_SAID, "tainted": False, "summary": "记了一条",
        "verdict": "allow", "rule": "R3", "reason": "", "created_at": created}
    base.update(kw)
    return Decision(**base)


async def test_sweep_deletes_expired_snapshot() -> None:
    """过 31 天后定时触发清理：撤回句柄没了，留痕行还在。"""
    env = Env()
    undo = GovernedUndo(storage=lambda: env.storage, bus=lambda: None,  # type: ignore[arg-type,return-value]
                        clock=lambda: env.clock.now)
    handle = await undo.register(A, command="notes.restore", inverse={"x": 1}, summary="改了")
    await env.sweeper.ensure(A)
    await env.clock.advance(timedelta(days=31).total_seconds())
    await env.bus.idle()
    assert await env.storage.documents.get(A, UNDOS, handle.undo_id) is None
    records = await env.storage.documents.query(A, RECORDS, limit=50)
    assert len(records.items) == 1
    # 排好了下一次
    assert len(await env.scheduler.pending(A, topic=SWEEP_TOPIC)) == 1


async def test_sweep_keeps_waiting_decisions() -> None:
    """31 天前未拍板的不删；31 天前已了结的删；29 天前已了结的不删。"""
    env = Env()
    old, recent = START - timedelta(days=31), START - timedelta(days=29)
    async with env.storage.unit_of_work(A) as uow:
        await DOCS.put_decision(uow, A, _decision(
            "dec_wait", old, waiting="unknown_outcome", outcome="unknown"), expected_version=None)
        await DOCS.put_decision(uow, A, _decision(
            "dec_old", old, outcome="done"), expected_version=None)
        await DOCS.put_decision(uow, A, _decision(
            "dec_new", recent, outcome="done"), expected_version=None)
    assert await env.sweeper.sweep(A) == (0, 1)
    left = {d.id for d in (await env.storage.documents.query(A, DECISIONS, limit=50)).items}
    assert left == {"dec_wait", "dec_new"}


async def test_ensure_is_idempotent() -> None:
    """ensure 两次（含新进程）只有一个待触发定时。"""
    env = Env()
    await env.sweeper.ensure(A)
    await env.sweeper.ensure(A)
    assert len(await env.scheduler.pending(A, topic=SWEEP_TOPIC)) == 1
    again = Sweeper(storage=lambda: env.storage, issuer=lambda: env.issuer,
                    scheduler=lambda: env.scheduler, profiles=lambda: FakeOwnerProfiles(),
                    clock=lambda: env.clock.now)
    await again.ensure(A)
    assert len(await env.scheduler.pending(A, topic=SWEEP_TOPIC)) == 1


async def test_on_decided_skips_inactive_owner(caplog: pytest.LogCaptureFixture) -> None:
    """主人不是 active：on_decided 跳过并记警告，不抛、不排定时。"""
    env = Env()
    env.issuer.inactive.add("own_a")
    envelope = EventEnvelope(
        event_id="evt_1", owner_id=OwnerId("own_a"), seq=1, type="governance.GateDecided",
        actor=Actor("owner", "own_a"), label=OWNER_LABEL, at=START, commission_id=None,
        causation_id=None, payload={})
    with caplog.at_level("WARNING"):
        await env.sweeper.on_decided(envelope)
    assert "不是 active" in caplog.text


async def _running_entry(env: Env, started_ago: timedelta) -> str:
    """造一个已过期、停在 running 的撤回句柄，``started_at`` 在 ``started_ago`` 之前。"""
    entry = UndoEntry(
        id="und_run", command="notes.restore", inverse={"x": 1}, summary="改了",
        status="running", created_at=START - timedelta(days=40),
        expires_at=START - timedelta(days=10), started_at=START - started_ago)
    async with env.storage.unit_of_work(A) as uow:
        await DOCS.put_undo(uow, A, entry, expected_version=None)
    return entry.id


async def test_sweep_deletes_stale_running_undo() -> None:
    """过期且 running 超过 1 天（进程崩溃遗留）：删掉，不让快照留过 30 天。"""
    env = Env()
    undo_id = await _running_entry(env, timedelta(days=2))
    assert await env.sweeper.sweep(A) == (1, 0)
    assert await env.storage.documents.get(A, UNDOS, undo_id) is None


async def test_sweep_keeps_fresh_running_undo() -> None:
    """过期但刚开始撤（1 分钟前）：留到下一次清理。"""
    env = Env()
    undo_id = await _running_entry(env, timedelta(minutes=1))
    assert await env.sweeper.sweep(A) == (0, 0)
    assert await env.storage.documents.get(A, UNDOS, undo_id) is not None
