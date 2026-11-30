"""持久定时端口的契约：假实现与 L3 的真实现都要过。

子类实现 ``make_storage``（可覆盖 ``close_storage``）、``make_scheduler``（收时钟、存储与作用域
签发器；定时器触发时必须经这个签发器取主人的系统作用域），必要时覆盖
``advance``（假实现推进 ``FakeClock``，真实现按自己的办法让时间走到点上）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import pytest

from server.kernel.workflow import events as _events  # noqa: F401  导入即登记 TimerFired
from tests.fakes.race_storage import RaceStorage
from tests.fakes.scheduler import COLLECTION, FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Document, Storage
    from server.kernel.workflow.ports import Scheduler

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


@runtime_checkable
class Closable(Protocol):
    """能停机的定时器（假实现有；真实现覆盖 ``close_scheduler``）。"""

    def close(self) -> None:
        """停机。"""
        ...


class SchedulerContract:
    """``Scheduler`` 端口的契约用例。"""

    async def make_storage(self) -> Storage:
        """造一个空存储。"""
        raise NotImplementedError

    async def close_storage(self, storage: Storage) -> None:
        """收尾；默认什么都不做。"""

    def make_scheduler(self, clock: FakeClock, storage: Storage,
                       issuer: ScopeIssuer) -> Scheduler:
        """造指向这个存储、时钟与签发器的定时器；同一存储上再造一个就是「重启」。"""
        raise NotImplementedError

    async def advance(self, clock: FakeClock, seconds: float) -> None:
        """让时间走过 ``seconds`` 秒并触发到点的定时。"""
        await clock.advance(seconds)

    async def close_scheduler(self, scheduler: Scheduler) -> None:
        """让定时器停机（停机后时间照走，不触发任何定时）；真实现覆盖成真的停进程。"""
        if not isinstance(scheduler, Closable):
            raise TypeError(f"{type(scheduler).__name__} 没有 close()：请覆盖 close_scheduler")
        scheduler.close()

    @pytest.fixture(autouse=True)
    async def _env(self, request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[None]:
        """每条用例一个时钟、一个存储、一个定时器；先记下 request 与临时目录供子类造存储用。"""
        self.request = request
        self.tmp = tmp_path
        self.clock = FakeClock(T0)
        raw = await self.make_storage()
        self.storage = RaceStorage(raw, collection=COLLECTION)  # 定时器拿到的是带争用注入的包装
        self.issuer = FakeScopeIssuer()
        self.sched = self.make_scheduler(self.clock, self.storage, self.issuer)
        yield
        await self.close_storage(raw)

    async def fired(self, scope: Scope) -> list[EventEnvelope]:
        """这位主人已投出的 ``workflow.TimerFired`` 事件。"""
        return await self.storage.read(scope, after_seq=0,  # type: ignore[attr-defined,no-any-return]
                                       types=["workflow.TimerFired"])

    async def put(self, scope: Scope, key: str, seconds: float, topic: str = "t",
                  **payload: Any) -> None:
        """登记一个 ``seconds`` 秒后的定时。"""
        await self.sched.schedule(scope, key=key, at=T0 + timedelta(seconds=seconds), topic=topic,
                                  payload=payload)

    async def test_fires_once_with_late_by(self) -> None:
        """时钟一下跳过 90 秒：只有一条事件，late_by_seconds 为 90，再走也不重发。"""
        await self.put(A, "k", 0, n=1)
        await self.advance(self.clock, 90)
        events = await self.fired(A)
        assert len(events) == 1
        assert events[0].payload == {"key": "k", "topic": "t", "payload": {"n": 1},
                                     "late_by_seconds": 90.0}
        await self.advance(self.clock, 600)
        assert len(await self.fired(A)) == 1
        assert await self.sched.pending(A) == []

    async def test_not_due_does_not_fire(self) -> None:
        """没到点不触发，仍在待办里。"""
        await self.put(A, "k", 100)
        await self.advance(self.clock, 99)
        assert await self.fired(A) == []
        assert [t.key for t in await self.sched.pending(A)] == ["k"]

    async def test_reschedule_same_key_replaces(self) -> None:
        """同 key 调两次：只触发一次，时间与载荷以后一次为准。"""
        await self.put(A, "k", 10, v="old")
        await self.put(A, "k", 100, v="new")
        await self.advance(self.clock, 50)
        assert await self.fired(A) == []
        await self.advance(self.clock, 60)
        events = await self.fired(A)
        assert len(events) == 1
        assert events[0].payload["payload"] == {"v": "new"}
        assert events[0].payload["late_by_seconds"] == 10.0

    async def test_cancel_returns_false_when_absent(self) -> None:
        """取消不存在的返回 False；取消存在的返回 True 且不再触发。"""
        assert await self.sched.cancel(A, key="nope") is False
        await self.put(A, "k", 10)
        assert await self.sched.cancel(A, key="k") is True
        assert await self.sched.cancel(A, key="k") is False
        await self.advance(self.clock, 100)
        assert await self.fired(A) == []

    async def test_pending_is_owner_scoped(self) -> None:
        """待办按主人隔离；同 key 在两个主人名下互不影响，别人也取消不了。"""
        await self.put(A, "k", 10, topic="x")
        await self.put(B, "k", 20, topic="y")
        assert [t.topic for t in await self.sched.pending(A)] == ["x"]
        assert [t.topic for t in await self.sched.pending(B)] == ["y"]
        assert await self.sched.cancel(B, key="k") is True
        assert [t.key for t in await self.sched.pending(A)] == ["k"]

    async def test_pending_sorted_and_filtered_by_topic(self) -> None:
        """待办按时间升序，可按 topic 过滤；返回完整的 Timer。"""
        await self.put(A, "late", 30, topic="a")
        await self.put(A, "early", 10, topic="b", x=1)
        timers = await self.sched.pending(A)
        assert [t.key for t in timers] == ["early", "late"]
        assert timers[0].at == T0 + timedelta(seconds=10)
        assert timers[0].payload == {"x": 1}
        assert [t.key for t in await self.sched.pending(A, topic="a")] == ["late"]

    async def test_fires_in_time_order_for_each_owner(self) -> None:
        """一次跳过多个时点：各自触发一次，同一主人内按时间先后，late 各按各的。"""
        await self.put(A, "second", 20)
        await self.put(A, "first", 10)
        await self.put(B, "other", 5)
        await self.advance(self.clock, 30)
        events = await self.fired(A)
        assert [e.payload["key"] for e in events] == ["first", "second"]
        assert [e.payload["late_by_seconds"] for e in events] == [20.0, 10.0]
        assert [e.payload["key"] for e in await self.fired(B)] == ["other"]

    async def test_survives_restart_and_fires_missed_once(self) -> None:
        """停机期间时间照走：重启后每个错过的定时补发一次，late_by 含停机时长。"""
        await self.put(A, "k1", 10)
        await self.put(B, "k2", 30)
        await self.close_scheduler(self.sched)
        await self.advance(self.clock, 70)  # 没有定时器在跑
        assert await self.fired(A) == []
        assert await self.fired(B) == []
        self.sched = self.make_scheduler(self.clock, self.storage, self.issuer)
        assert [t.key for t in await self.sched.pending(A)] == ["k1"]
        await self.advance(self.clock, 10)
        assert [e.payload["late_by_seconds"] for e in await self.fired(A)] == [70.0]
        assert [e.payload["late_by_seconds"] for e in await self.fired(B)] == [50.0]
        await self.advance(self.clock, 100)
        assert len(await self.fired(A)) == 1
        assert len(await self.fired(B)) == 1

    async def test_inactive_owner_is_skipped_others_fire(self) -> None:
        """有主人不是 active：跳过他、其余主人照常触发；他恢复后补发一次。"""
        await self.put(A, "ka", 10)
        await self.put(B, "kb", 10)
        self.issuer.inactive.add(A.owner_id)
        await self.advance(self.clock, 20)
        assert await self.fired(A) == []
        assert [e.payload["key"] for e in await self.fired(B)] == ["kb"]
        assert [t.key for t in await self.sched.pending(A)] == ["ka"]
        self.issuer.inactive.discard(A.owner_id)
        await self.advance(self.clock, 5)
        assert [e.payload["late_by_seconds"] for e in await self.fired(A)] == [15.0]
        assert len(await self.fired(B)) == 1

    # ---- 与别的写者争用 ----
    # 语义：schedule 返回后，新时间处必有待办定时，除非它此后已触发；输给触发的改期会重建。
    # 用 ``RaceStorage`` 确定地造竞态：先取快照，让别的写者做完，再让被测写者读到过期快照。

    async def snapshot(self, scope: Scope, key: str) -> Document | None:
        """事务外读一份定时文档的快照。"""
        return await self.storage.documents.get(scope, COLLECTION, key)

    async def test_reschedule_racing_fire_recreates_timer(self) -> None:
        """改期读到过期文档、定时已被触发抽走：重试后在新时间重建定时，事件仍只有一条。"""
        await self.put(A, "k", 10)
        stale = await self.snapshot(A, "k")
        await self.advance(self.clock, 20)
        new = T0 + timedelta(seconds=5000)
        self.storage.stale_next_get(stale)
        await self.sched.schedule(A, key="k", at=new, topic="t", payload={"v": 2})
        assert self.storage.conflicts >= 1
        assert len(await self.fired(A)) == 1
        assert [t.at for t in await self.sched.pending(A)] == [new]

    async def test_cancel_racing_fire_returns_false(self) -> None:
        """取消读到过期文档、定时已被触发抽走：返回 False，事件一条，没有残留。"""
        await self.put(A, "k", 10)
        stale = await self.snapshot(A, "k")
        await self.advance(self.clock, 20)
        self.storage.stale_next_get(stale)
        assert await self.sched.cancel(A, key="k") is False
        assert self.storage.conflicts >= 1
        assert len(await self.fired(A)) == 1
        assert await self.sched.pending(A) == []

    async def test_cancel_racing_reschedule_retries(self) -> None:
        """取消读到旧版本、期间被改期：版本冲突后重试，取消成功，不触发。"""
        await self.put(A, "k", 10)
        stale = await self.snapshot(A, "k")
        await self.put(A, "k", 20)
        self.storage.stale_next_get(stale)
        assert await self.sched.cancel(A, key="k") is True
        assert self.storage.conflicts >= 1
        await self.advance(self.clock, 100)
        assert await self.fired(A) == []
        assert await self.sched.pending(A) == []

    async def test_concurrent_schedule_same_key_keeps_last_write(self) -> None:
        """同 key 的两次改期交错：后写的读到过期版本，冲突后重试，最终只剩后写的时间。"""
        await self.put(A, "k", 10)
        stale = await self.snapshot(A, "k")
        await self.put(A, "k", 20)
        last = T0 + timedelta(seconds=30)
        self.storage.stale_next_get(stale)
        await self.sched.schedule(A, key="k", at=last, topic="t", payload={})
        assert self.storage.conflicts >= 1
        assert [t.at for t in await self.sched.pending(A)] == [last]

    async def test_concurrent_first_insert_keeps_last_write(self) -> None:
        """同 key 并发首次登记：后写的以为没有（过期的空读），冲突后重试，最终只剩后写的时间。"""
        await self.put(A, "new", 20)
        last = T0 + timedelta(seconds=30)
        self.storage.stale_next_get(None)
        await self.sched.schedule(A, key="new", at=last, topic="t", payload={})
        assert self.storage.conflicts >= 1
        assert [t.at for t in await self.sched.pending(A)] == [last]

    async def test_naive_datetime_rejected(self) -> None:
        """不带时区的时间不接受。"""
        with pytest.raises(ValueError, match="时区"):
            await self.sched.schedule(A, key="k", at=datetime(2026, 12, 1), topic="t", payload={})
