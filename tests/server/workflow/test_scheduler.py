"""``DurableScheduler`` 的验收测试：重启、改期、取消、同刻多条、合盖补发、过期、载荷上限、工作者循环。"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.workflow import events as _events  # noqa: F401  导入即登记 TimerFired
from server.kernel.workflow.scheduler import DurableScheduler
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from pathlib import Path

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.storage.ports import Storage

T0 = datetime(2026, 12, 1, 8, tzinfo=UTC)
A = scope_for("own_a")


def _sched(storage: Storage, clock: FakeClock) -> DurableScheduler:
    """造指向这个存储与假时钟的定时器。"""
    return DurableScheduler(storage, issuer=FakeScopeIssuer(), now=lambda: clock.now)


async def _fired(storage: Storage) -> list[EventEnvelope]:
    """A 已投出的 TimerFired。"""
    return await storage.read(A, after_seq=0, types=["workflow.TimerFired"])  # type: ignore[attr-defined,no-any-return]


async def _step(sched: DurableScheduler, clock: FakeClock, seconds: float) -> None:
    """推进时钟并触发。"""
    await clock.advance(seconds)
    await sched.fire_due()


async def test_restart_midway_fires_once_at_new_instance() -> None:
    """中途重启：新实例到点触发一次，late 为 0，之后不再发。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s1 = _sched(storage, clock)
    await s1.schedule(A, key="k", at=T0 + timedelta(seconds=60), topic="t", payload={})
    await _step(s1, clock, 30)
    s1.close()
    s2 = _sched(storage, clock)
    await _step(s2, clock, 30)
    events = await _fired(storage)
    assert len(events) == 1
    assert events[0].payload["late_by_seconds"] == 0.0
    await _step(s2, clock, 600)
    assert len(await _fired(storage)) == 1


async def test_reschedule_fires_only_at_new_time() -> None:
    """改期后只在新时间触发，旧时间不触发。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s = _sched(storage, clock)
    await s.schedule(A, key="k", at=T0 + timedelta(seconds=10), topic="t", payload={})
    await s.schedule(A, key="k", at=T0 + timedelta(seconds=100), topic="t", payload={})
    await _step(s, clock, 50)
    assert await _fired(storage) == []
    await _step(s, clock, 60)
    events = await _fired(storage)
    assert len(events) == 1
    assert events[0].payload["late_by_seconds"] == 10.0


async def test_cancel_never_fires() -> None:
    """取消后永不触发。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s = _sched(storage, clock)
    await s.schedule(A, key="k", at=T0 + timedelta(seconds=10), topic="t", payload={})
    assert await s.cancel(A, key="k") is True
    await _step(s, clock, 1000)
    assert await _fired(storage) == []


async def test_hundred_timers_same_instant_each_fire_once() -> None:
    """同一时刻 100 条：各一次，顺序为 key 字典序。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s = _sched(storage, clock)
    keys = [f"k{i:03d}" for i in range(100)]
    for key in reversed(keys):
        await s.schedule(A, key=key, at=T0 + timedelta(seconds=5), topic="t", payload={})
    await _step(s, clock, 10)
    got = [e.payload["key"] for e in await _fired(storage)]
    assert got == sorted(keys)
    assert len(set(got)) == 100


async def test_lid_closed_sqlite_catch_up_within_one_second(tmp_path: Path) -> None:
    """合盖：库关了、时钟走了一小时，重开后一秒内补发，late 为 3540。"""
    clock = FakeClock(T0)
    storage = await SqliteStorage.open(tmp_path / "core.db", blob_dir=tmp_path / "blobs")
    s1 = _sched(storage, clock)
    await s1.schedule(A, key="k", at=T0 + timedelta(seconds=60), topic="t", payload={})
    await _step(s1, clock, 10)
    s1.close()
    await storage.close()
    await clock.advance(3590)
    storage = await SqliteStorage.open(tmp_path / "core.db", blob_dir=tmp_path / "blobs")
    s2 = _sched(storage, clock)
    task = asyncio.create_task(s2.run())
    deadline = time.monotonic() + 1.0
    events: list[EventEnvelope] = []
    while time.monotonic() < deadline and not events:
        await asyncio.sleep(0.02)
        events = await _fired(storage)
    s2.close()
    await asyncio.wait_for(task, 2)
    assert len(events) == 1
    assert events[0].payload["late_by_seconds"] == 3540.0
    s3 = _sched(storage, clock)
    task = asyncio.create_task(s3.run())
    await asyncio.sleep(1.2)
    s3.close()
    await asyncio.wait_for(task, 2)
    assert len(await _fired(storage)) == 1
    await storage.close()


async def test_past_time_fires_immediately_with_late() -> None:
    """排在过去：下一次 fire_due 触发，late 为 30。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s = _sched(storage, clock)
    await s.schedule(A, key="k", at=T0 - timedelta(seconds=30), topic="t", payload={})
    assert await s.fire_due() == 1
    assert (await _fired(storage))[0].payload["late_by_seconds"] == 30.0


async def test_payload_over_4kb_rejected() -> None:
    """载荷超 4096 字节：抛 ValueError，不登记。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s = _sched(storage, clock)
    with pytest.raises(ValueError, match="4"):
        await s.schedule(A, key="k", at=T0, topic="t", payload={"x": "a" * 5000})
    assert await s.pending(A) == []


async def test_run_loop_fires_due_timer() -> None:
    """真时钟下工作者循环触发 0.2 秒后的定时。"""
    storage = MemoryStorage()
    s = DurableScheduler(storage, issuer=FakeScopeIssuer(), now=lambda: datetime.now(UTC))
    await s.schedule(A, key="k", at=datetime.now(UTC) + timedelta(seconds=0.2), topic="t",
                     payload={})
    task = asyncio.create_task(s.run())
    deadline = time.monotonic() + 1.5
    events: list[EventEnvelope] = []
    while time.monotonic() < deadline and not events:
        await asyncio.sleep(0.05)
        events = await _fired(storage)
    s.close()
    await asyncio.wait_for(task, 2)
    assert len(events) == 1


async def test_closed_fire_due_returns_zero() -> None:
    """停机后 fire_due 返回 0。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s = _sched(storage, clock)
    await s.schedule(A, key="k", at=T0, topic="t", payload={})
    s.close()
    assert await s.fire_due() == 0


class _FlakyIssuer(FakeScopeIssuer):
    """前 ``failures`` 次签发抛一次普通错误，之后正常。"""

    def __init__(self, failures: int) -> None:
        """记下剩余失败次数。"""
        super().__init__()
        self.failures = failures

    async def system(self, owner_id, *, actor_id):  # type: ignore[no-untyped-def]
        """先失败几次再放行。"""
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("瞬时故障")
        return await super().system(owner_id, actor_id=actor_id)


async def test_transient_failure_while_firing_does_not_drop_timer() -> None:
    """触发途中抛错：条目放回堆，下一轮照样触发。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s = DurableScheduler(storage, issuer=FakeScopeIssuer(), now=lambda: clock.now)
    await s.fire_due()  # 先把堆加载完
    await s.schedule(A, key="k", at=T0 + timedelta(seconds=5), topic="t", payload={})
    s._issuer = _FlakyIssuer(1)  # type: ignore[assignment]
    await clock.advance(10)
    assert await s.fire_due() == 0  # 单条失败被隔离，不抛
    assert await s.fire_due() == 0  # 退避 1 秒内不重试
    await clock.advance(1)
    assert await s.fire_due() == 1
    assert len(await _fired(storage)) == 1


async def test_transient_failure_while_loading_is_retried() -> None:
    """启动加载途中抛错：下一轮整体重新加载，定时不丢。"""
    storage, clock = MemoryStorage(), FakeClock(T0)
    s1 = DurableScheduler(storage, issuer=FakeScopeIssuer(), now=lambda: clock.now)
    await s1.schedule(A, key="k", at=T0 + timedelta(seconds=5), topic="t", payload={})
    s1.close()
    s2 = DurableScheduler(storage, issuer=_FlakyIssuer(1), now=lambda: clock.now)
    await clock.advance(10)
    assert await s2.fire_due() == 0  # 加载失败被隔离，不抛
    assert await s2.fire_due() == 1


class _PoisonIssuer(FakeScopeIssuer):
    """``poison`` 里的主人签发时抛 RuntimeError（不是 OwnerInactive）。"""

    def __init__(self) -> None:
        """初始没有毒主人。"""
        super().__init__()
        self.poison: set[str] = set()

    async def system(self, owner_id, *, actor_id):  # type: ignore[no-untyped-def]
        """毒主人抛错，其余正常。"""
        if owner_id in self.poison:
            raise RuntimeError("坏了")
        return await super().system(owner_id, actor_id=actor_id)


async def test_poison_timer_does_not_block_others() -> None:
    """A 的定时一直失败：B 的照常触发，A 的仍待办，问题消除后下一轮触发。"""
    b = scope_for("own_b")
    storage, clock = MemoryStorage(), FakeClock(T0)
    issuer = _PoisonIssuer()
    s = DurableScheduler(storage, issuer=issuer, now=lambda: clock.now)
    await s.schedule(A, key="ka", at=T0 + timedelta(seconds=10), topic="t", payload={})
    await s.schedule(b, key="kb", at=T0 + timedelta(seconds=20), topic="t", payload={})
    issuer.poison.add("own_a")
    await clock.advance(30)
    assert await s.fire_due() == 1
    assert len(await storage.read(b, after_seq=0, types=["workflow.TimerFired"])) == 1  # type: ignore[attr-defined]
    assert [t.key for t in await s.pending(A)] == ["ka"]
    issuer.poison.clear()
    await clock.advance(1)  # 过了第一档退避
    assert await s.fire_due() == 1
    assert len(await _fired(storage)) == 1


_HIDDEN = "机密-payload-内容"
"""异常消息里不该进日志的内容（调用帧里的源码行只出现变量名）。"""


class _SecretPoisonIssuer(FakeScopeIssuer):
    """毒主人签发时抛带「机密」消息的 RuntimeError，并数被叫了几次。"""

    def __init__(self) -> None:
        """初始没有毒主人。"""
        super().__init__()
        self.poison: set[str] = set()
        self.calls = 0

    async def system(self, owner_id, *, actor_id):  # type: ignore[no-untyped-def]
        """毒主人抛错（消息里有不该进日志的内容），其余正常。"""
        if owner_id in self.poison:
            self.calls += 1
            raise RuntimeError(_HIDDEN)
        return await super().system(owner_id, actor_id=actor_id)


async def test_poison_timer_logs_once_backs_off_and_fires_when_fixed(
        caplog: pytest.LogCaptureFixture) -> None:
    """一直失败的定时：多轮只记一条日志、不带异常消息；按 1、5 秒退避重试，修好后触发。"""
    caplog.set_level(logging.DEBUG, logger="server.kernel.workflow.scheduler")
    storage, clock = MemoryStorage(), FakeClock(T0)
    issuer = _SecretPoisonIssuer()
    s = DurableScheduler(storage, issuer=issuer, now=lambda: clock.now)
    await s.fire_due()  # 先把堆加载完
    await s.schedule(A, key="ka", at=T0 + timedelta(seconds=1), topic="t", payload={})
    issuer.poison.add("own_a")
    await clock.advance(1)
    for _ in range(40):  # 4 秒，每 0.1 秒一轮
        assert await s.fire_due() == 0
        await clock.advance(0.1)
    # 第 1 秒失败一次，第 2 秒（退避 1 秒后）再试一次，下一次要等到第 7 秒
    assert issuer.calls == 2
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "RuntimeError" in warnings[0].getMessage()
    assert _HIDDEN not in caplog.text
    assert all(r.exc_info is None for r in caplog.records)
    issuer.poison.clear()
    assert await s.fire_due() == 0  # 退避没到
    await clock.advance(2)
    assert await s.fire_due() == 1
    assert len(await _fired(storage)) == 1


async def test_failing_owner_load_logs_once(caplog: pytest.LogCaptureFixture) -> None:
    """加载一位主人一直失败：每轮重试，但只记一条日志、不带异常消息；恢复后补发。"""
    caplog.set_level(logging.DEBUG, logger="server.kernel.workflow.scheduler")
    storage, clock = MemoryStorage(), FakeClock(T0)
    s1 = _sched(storage, clock)
    await s1.schedule(A, key="k", at=T0 + timedelta(seconds=1), topic="t", payload={})
    s1.close()
    issuer = _SecretPoisonIssuer()
    issuer.poison.add("own_a")
    s2 = DurableScheduler(storage, issuer=issuer, now=lambda: clock.now)
    await clock.advance(2)
    for _ in range(10):
        assert await s2.fire_due() == 0
    assert issuer.calls == 10
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1
    assert _HIDDEN not in caplog.text
    issuer.poison.clear()
    assert await s2.fire_due() == 1


async def test_run_loop_round_failure_logs_once(caplog: pytest.LogCaptureFixture) -> None:
    """``owners()`` 一直失败：工作者循环每轮重来，但只记一条日志、不带异常消息。"""
    caplog.set_level(logging.DEBUG, logger="server.kernel.workflow.scheduler")

    class _Broken(MemoryStorage):
        """列主人时抛带内容的错误。"""

        async def owners(self):  # type: ignore[no-untyped-def,override]
            """总是失败。"""
            raise RuntimeError(_HIDDEN)
            yield  # pragma: no cover

    s = DurableScheduler(_Broken(), issuer=FakeScopeIssuer(), now=lambda: T0,
                         tick_seconds=0.01)
    task = asyncio.create_task(s.run())
    await asyncio.sleep(0.2)
    s.close()
    await asyncio.wait_for(task, 2)
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == 1
    assert _HIDDEN not in caplog.text
