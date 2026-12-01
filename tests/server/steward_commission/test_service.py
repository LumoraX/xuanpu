"""委托服务：开启去重、事件与快照一致、超期只发一次、定时撤销、主人隔离。"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.contexts.steward.commission import events as ev
from server.contexts.steward.commission.api import Blocker, CommissionStep
from server.contexts.steward.commission.application.overdue import (
    OVERDUE_HANDLER,
    OverdueHandler,
)
from server.contexts.steward.commission.application.service import (
    COLLECTION,
    EXPECT_TOPIC,
    CommissionService,
    expect_key,
)
from server.contexts.steward.commission.domain.model import replay, to_body
from server.kernel.errors import NotFoundError
from server.kernel.events.dispatcher import DurableDispatcher
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.workflow.scheduler import DurableScheduler
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.storage.ports import Storage

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
ALL_TYPES = {"steward.CommissionOpened", "steward.CommissionStepRecorded",
             "steward.CommissionBlocked", "steward.CommissionOverdue",
             "steward.CommissionClosed", "steward.CommissionReopened"}
_ = ev  # 确保事件登记


def _step(kind: str, expect_by: datetime | None = None) -> CommissionStep:
    """造一步。"""
    return CommissionStep(kind, "步", None, expect_by)  # type: ignore[arg-type]


class _Env:
    """一套装配：存储、时钟、真定时器、真分发器、服务。"""

    def __init__(self, storage: Storage) -> None:
        """接线，处理器挂上分发器。"""
        self.storage = storage
        self.clock = FakeClock(T0)
        self.issuer = FakeScopeIssuer()
        self.sched = DurableScheduler(storage, issuer=self.issuer, now=lambda: self.clock.now)
        self.cm = CommissionService(storage, self.sched, now=lambda: self.clock.now)
        self.dispatcher = self.make_dispatcher()

    def make_dispatcher(self) -> DurableDispatcher:
        """造分发器并登记超期处理器。"""
        d = DurableDispatcher(self.storage, self.storage, issuer=self.issuer,  # type: ignore[arg-type]
                              now=lambda: self.clock.now)
        d.on("workflow.TimerFired",
             OverdueHandler(self.storage, self.issuer, now=lambda: self.clock.now),
             name=OVERDUE_HANDLER)
        d.attach()
        return d

    async def advance(self, seconds: float) -> None:
        """推进时钟、触发到点定时、等分发完。"""
        await self.clock.advance(seconds)
        await self.sched.fire_due()
        await self.dispatcher.idle()

    async def events(self, scope=A, types=ALL_TYPES):  # type: ignore[no-untyped-def]
        """读委托事件。"""
        return await self.storage.read(scope, types=types)  # type: ignore[attr-defined]


@pytest.fixture(params=["memory", "sqlite"])
async def env(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[_Env]:
    """内存与 SQLite 两种存储。"""
    storage: Storage
    if request.param == "memory":
        storage = MemoryStorage()
    else:
        storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "blobs")
    e = _Env(storage)
    yield e
    await e.dispatcher.aclose()
    e.sched.close()
    if request.param == "sqlite":
        await storage.close()  # type: ignore[attr-defined]


async def _count(env: _Env, type_: str) -> int:
    """某类事件条数。"""
    return len([x for x in await env.events() if x.type == type_])


async def test_open_twice_same_source_and_brief_is_one(env: _Env) -> None:
    """同来源同 brief 只开一件；不同 brief 是两件。"""
    one = await env.cm.open(A, "订机票", source_message_id="m1")
    again = await env.cm.open(A, "订机票", source_message_id="m1")
    other = await env.cm.open(A, "订酒店", source_message_id="m1")
    assert one.id == again.id != other.id
    assert await _count(env, "steward.CommissionOpened") == 2


async def test_concurrent_open_is_one(env: _Env) -> None:
    """并发两次开启得到同一件，Opened 恰好一条。"""
    a, b = await asyncio.gather(env.cm.open(A, "x", source_message_id="m"),
                                env.cm.open(A, "x", source_message_id="m"))
    assert a.id == b.id
    assert await _count(env, "steward.CommissionOpened") == 1


async def test_events_carry_commission_id_and_replay_matches_snapshot(env: _Env) -> None:
    """验收 10：事件都带 commission_id，重放等于快照。"""
    c = await env.cm.open(A, "订机票", source_message_id="m")
    await env.cm.advance(A, c.id, _step("dispatched", T0 + timedelta(seconds=60)))
    await env.cm.block(A, c.id, Blocker("缺证件", ("改天",), "护照号"))
    await env.cm.advance(A, c.id, _step("progress"))
    await env.cm.close(A, c.id, "完成")
    await env.cm.reopen(A, c.id)
    events = await env.events()
    assert {e.commission_id for e in events} == {c.id}
    assert len(events) == 6
    doc = await env.storage.documents.get(A, COLLECTION, c.id)
    assert doc is not None
    assert to_body(replay((e.type, e.payload) for e in events)) == doc.body


async def test_overdue_fires_once(env: _Env) -> None:
    """验收 11：过期只发一次，重送也一次。"""
    c = await env.cm.open(A, "x", source_message_id="m")
    await env.cm.advance(A, c.id, _step("dispatched", T0 + timedelta(seconds=60)))
    await env.advance(61)
    assert await _count(env, "steward.CommissionOverdue") == 1
    # 重送：清掉游标，新分发器重新读全部事件
    await env.dispatcher.aclose()
    async with env.storage.unit_of_work(A) as uow:  # 游标文档属于主人 A 的作用域
        await uow.documents.delete(A, "events.cursor", OVERDUE_HANDLER,
                                   expected_version=(await env.storage.documents.get(
                                       A, "events.cursor", OVERDUE_HANDLER)).version)  # type: ignore[union-attr]
    env.dispatcher = env.make_dispatcher()
    await env.dispatcher.reconcile()
    await env.dispatcher.idle()
    assert await _count(env, "steward.CommissionOverdue") == 1


async def test_redelivery_same_envelope_is_noop(env: _Env) -> None:
    """同一信封直接再调处理器：不再发。"""
    c = await env.cm.open(A, "x", source_message_id="m")
    await env.cm.advance(A, c.id, _step("dispatched", T0 + timedelta(seconds=60)))
    await env.advance(61)
    fired = [e for e in await env.events(types={"workflow.TimerFired"})]
    assert len(fired) == 1
    handler = OverdueHandler(env.storage, env.issuer, now=lambda: env.clock.now)
    await handler(fired[0])
    assert await _count(env, "steward.CommissionOverdue") == 1


async def test_no_overdue_when_next_step_before_deadline(env: _Env) -> None:
    """期限前又走一步（不带 expect_by）：定时撤掉，不发 Overdue。"""
    c = await env.cm.open(A, "x", source_message_id="m")
    await env.cm.advance(A, c.id, _step("dispatched", T0 + timedelta(seconds=60)))
    await env.advance(30)
    await env.cm.advance(A, c.id, _step("progress"))
    await env.advance(90)
    assert await _count(env, "steward.CommissionOverdue") == 0
    assert await env.sched.pending(A, topic=EXPECT_TOPIC) == []


async def test_close_cancels_expect_timer(env: _Env) -> None:
    """收口撤掉定时。"""
    c = await env.cm.open(A, "x", source_message_id="m")
    await env.cm.advance(A, c.id, _step("dispatched", T0 + timedelta(seconds=60)))
    assert [t.key for t in await env.sched.pending(A)] == [expect_key(c.id)]
    await env.cm.close(A, c.id, "完")
    assert await env.sched.pending(A) == []
    await env.advance(120)
    assert await _count(env, "steward.CommissionOverdue") == 0


async def test_naive_expect_by_rejected(env: _Env) -> None:
    """expect_by 不带时区抛 ValueError。"""
    c = await env.cm.open(A, "x", source_message_id="m")
    with pytest.raises(ValueError):
        await env.cm.advance(A, c.id, _step("dispatched", datetime(2026, 12, 1, 9, 0)))


async def test_other_owner_cannot_touch(env: _Env) -> None:
    """别的主人推不动，也取不到。"""
    c = await env.cm.open(A, "x", source_message_id="m")
    with pytest.raises(NotFoundError):
        await env.cm.close(B, c.id, "越权")
    assert await env.cm.get(B, c.id) is None


async def test_late_sync_does_not_delete_newer_timer(env: _Env) -> None:
    """A 的提交后同步迟到，B 已带 expect_by 推进：定时仍在 B 的时间。"""
    gate = asyncio.Event()
    entered = asyncio.Event()

    class _Slow(CommissionService):
        """第一次同步先等闸门，模拟迟到。"""

        slowed = False

        async def _sync_expect_timer(self, scope, commission_id):  # type: ignore[no-untyped-def]
            """首个调用者等到 B 全做完。"""
            if not _Slow.slowed:
                _Slow.slowed = True
                entered.set()
                await gate.wait()
            await super()._sync_expect_timer(scope, commission_id)

    cm = _Slow(env.storage, env.sched, now=lambda: env.clock.now)
    c = await cm.open(A, "x", source_message_id="m")
    task = asyncio.create_task(cm.advance(A, c.id, _step("dispatched")))  # A：无 expect_by
    await entered.wait()
    by = T0 + timedelta(seconds=600)
    await cm.advance(A, c.id, _step("progress", by))  # B：带 expect_by，已同步
    gate.set()
    await task
    pending = await env.sched.pending(A, topic=EXPECT_TOPIC)
    assert [(t.key, t.at) for t in pending] == [(expect_key(c.id), by)]
    assert pending[0].payload["revision"] == 3


async def test_reopen_rearms_timer(env: _Env) -> None:
    """收口撤了定时，重开按最后一步的 expect_by 重新排。"""
    by = T0 + timedelta(seconds=600)
    c = await env.cm.open(A, "x", source_message_id="m")
    await env.cm.advance(A, c.id, _step("dispatched", by))
    await env.cm.close(A, c.id, "完")
    assert await env.sched.pending(A) == []
    await env.cm.reopen(A, c.id)
    pending = await env.sched.pending(A, topic=EXPECT_TOPIC)
    assert [t.at for t in pending] == [by]


_HIDDEN = "机密-定时故障内容"
"""异常消息里不该进日志的内容。"""


async def test_timer_sync_failure_after_commit_still_returns(
        env: _Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """提交后同步定时失败：不往外抛（调用方不会去重试一个已提交的写），返回已提交的委托，
    只记异常类名；提交前排的定时加上 revision 检查保证不会误发超期。"""
    caplog.set_level(logging.DEBUG, logger="server.contexts.steward.commission")
    c = await env.cm.open(A, "x", source_message_id="m")
    real_schedule = env.sched.schedule
    calls = {"schedule": 0}

    async def schedule(scope, **kw):  # type: ignore[no-untyped-def]
        """第一次（提交前）照常排，之后（提交后的同步）一律失败。"""
        calls["schedule"] += 1
        if calls["schedule"] > 1:
            raise RuntimeError(_HIDDEN)
        await real_schedule(scope, **kw)

    async def cancel(scope, *, key):  # type: ignore[no-untyped-def]
        """撤定时一律失败。"""
        raise RuntimeError(_HIDDEN)

    monkeypatch.setattr(env.sched, "schedule", schedule)
    monkeypatch.setattr(env.sched, "cancel", cancel)
    advanced = await env.cm.advance(A, c.id, _step("dispatched", T0 + timedelta(seconds=60)))
    assert advanced.state == "dispatched"
    closed = await env.cm.close(A, c.id, "完成")
    assert closed.state == "closed"
    got = await env.cm.get(A, c.id)
    assert got is not None and got.state == "closed"
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 2 and all("RuntimeError" in m for m in warnings)
    assert _HIDDEN not in caplog.text
    # 没撤掉的陈旧定时到点：委托已收口，不发超期
    await env.advance(61)
    assert await _count(env, "steward.CommissionOverdue") == 0
