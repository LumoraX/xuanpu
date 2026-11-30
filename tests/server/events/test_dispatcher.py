"""``DurableDispatcher`` 的验收用例：顺序、崩溃重送、慢主人不拖累、退避重试、新类型补发。"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest

from server.kernel.events.dispatcher import (
    CURSOR_COLLECTION,
    DISPATCH_ACTOR,
    DurableDispatcher,
)
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.events_suite import A, B, commit
from tests.fakes.events import Happened as _Happened  # noqa: F401  导入即登记测试事件
from tests.fakes.scope import FakeScopeIssuer, system_scope

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Sequence
    from pathlib import Path

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

T0 = datetime(2026, 12, 1, tzinfo=UTC)
WAIT = 2.0
"""等异步结果的上限（秒）。"""


class _Clock:
    """可拨的时钟。"""

    def __init__(self) -> None:
        """从 T0 开始。"""
        self.now = T0

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now


def _make(storage: Storage, clock: Callable[[], datetime], *,
          issuer: FakeScopeIssuer | None = None, **kw: Any) -> DurableDispatcher:
    """造分发器并挂上提交提示。"""
    d = DurableDispatcher(storage, cast("Any", storage), issuer=issuer or FakeScopeIssuer(),
                          now=clock, **kw)
    d.attach()
    return d


async def _cursor(storage: Storage, owner: str, name: str) -> dict[str, Any]:
    """读游标文档体（系统作用域）。"""
    doc = await storage.documents.get(system_scope(owner, DISPATCH_ACTOR), CURSOR_COLLECTION,
                                      name)
    assert doc is not None
    return doc.body


async def _linked(storage: Storage, scope: Scope) -> None:
    """提交一条 ``test.Linked``。"""
    async with storage.unit_of_work(scope) as uow:
        uow.events.append("test.Linked", {"todo_id": "t"}, label=OWNER_LABEL)


async def test_thousand_events_in_order() -> None:
    """主人 A 分 10 个事务提交 1,000 条：处理器按 seq 恰好收到 1..1000，游标停在 1000。"""
    storage = MemoryStorage()
    d = _make(storage, _Clock())
    seen: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下 seq。"""
        seen.append(envelope.seq)

    d.on("test.Happened", handler, name="h")
    for _ in range(10):
        await commit(storage, A, 100)
    await asyncio.wait_for(d.idle(), WAIT * 5)
    assert seen == list(range(1, 1001))
    assert (await _cursor(storage, "own_a", "h"))["last_seq"] == 1000
    assert d.stats()["delivered"] == 1000
    await d.aclose()


class _HangingCursorStorage:
    """包一层存储：第一次写 ``events.cursor`` 时永远挂住（模拟处理器之后、游标之前进程被杀）。"""

    def __init__(self, inner: Any, *, fail_once: bool = False) -> None:
        """包住真存储；``fail_once`` 为真时第一次写游标改为抛错（不挂住）。"""
        self.inner = inner
        self.documents = inner.documents
        self.hung = asyncio.Event()
        self.fail_once = fail_once
        self.hang = not fail_once

    def unit_of_work(self, scope: Scope) -> _HangingUow:
        """事务包一层。"""
        return _HangingUow(self, self.inner.unit_of_work(scope))

    def owners(self) -> AsyncIterator[Any]:
        """透传。"""
        return self.inner.owners()

    def on_commit(self, listener: Callable[[Any, int], None]) -> None:
        """透传。"""
        self.inner.on_commit(listener)

    async def read(self, scope: Scope, **kw: Any) -> list[EventEnvelope]:
        """透传。"""
        return await self.inner.read(scope, **kw)


class _HangingUow:
    """事务包装：``documents.put`` 写游标时挂住。"""

    def __init__(self, outer: _HangingCursorStorage, inner: Any) -> None:
        """记下外层与真事务。"""
        self.outer = outer
        self.inner = inner

    async def __aenter__(self) -> _HangingUow:
        """进真事务，换上会挂住的文档写。"""
        uow = await self.inner.__aenter__()
        self.events = uow.events
        self.documents = _HangingDocs(self.outer, uow.documents)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        """透传。"""
        await self.inner.__aexit__(*exc)


class _HangingDocs:
    """写游标时挂住，其余透传。"""

    def __init__(self, outer: _HangingCursorStorage, inner: Any) -> None:
        """记下外层与真文档。"""
        self.outer = outer
        self.inner = inner

    async def get(self, *args: Any, **kw: Any) -> Any:
        """透传。"""
        return await self.inner.get(*args, **kw)

    async def put(self, scope: Scope, collection: str, id: str, body: dict[str, Any],
                  **kw: Any) -> Any:
        """写游标就挂住（永不返回）；``fail_once`` 模式下第一次抛错、之后照常写。"""
        if collection == CURSOR_COLLECTION and self.outer.fail_once:
            self.outer.fail_once = False
            raise OSError("disk full")
        if collection == CURSOR_COLLECTION and self.outer.hang:
            self.outer.hung.set()
            await asyncio.Event().wait()
        return await self.inner.put(scope, collection, id, body, **kw)


async def test_crash_between_handler_and_cursor_redelivers_once(tmp_path: Path) -> None:
    """处理器成功、游标没落库就「杀进程」：重启后这一条恰好再送一次，之后的只送一次。"""
    storage = await SqliteStorage.open(tmp_path / "x.db", blob_dir=tmp_path / "b")
    calls: list[int] = []
    effects: set[str] = set()
    got = asyncio.Event()

    async def handler(envelope: EventEnvelope) -> None:
        """按 event_id 记效果（幂等）。"""
        calls.append(envelope.seq)
        effects.add(envelope.event_id)
        got.set()

    hanging = _HangingCursorStorage(storage)
    first = _make(cast("Any", hanging), _Clock())
    first.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await asyncio.wait_for(got.wait(), WAIT)
    await asyncio.wait_for(hanging.hung.wait(), WAIT)
    await asyncio.wait_for(first.aclose(), WAIT)

    second = _make(storage, _Clock())
    second.on("test.Happened", handler, name="h")
    await second.reconcile()
    await asyncio.wait_for(second.idle(), WAIT)
    assert calls == [1, 1]
    assert len(effects) == 1
    await commit(storage, A)
    await asyncio.wait_for(second.idle(), WAIT)
    assert calls == [1, 1, 2]
    await second.aclose()
    await storage.close()


async def test_cursor_write_failure_does_not_recall_handler() -> None:
    """处理器成功后游标写失败：下一轮只补写游标，不重调处理器。"""
    storage = MemoryStorage()
    flaky = _HangingCursorStorage(storage, fail_once=True)
    d = _make(cast("Any", flaky), _Clock())
    calls: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下 seq。"""
        calls.append(envelope.seq)

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await asyncio.wait_for(d.idle(), WAIT)
    assert calls == [1]
    assert await storage.documents.get(system_scope("own_a", DISPATCH_ACTOR),
                                       CURSOR_COLLECTION, "h") is None
    await d.reconcile()
    await asyncio.wait_for(d.idle(), WAIT)
    assert calls == [1]
    assert (await _cursor(storage, "own_a", "h"))["last_seq"] == 1
    await commit(storage, A)
    await asyncio.wait_for(d.idle(), WAIT)
    assert calls == [1, 2]
    await d.aclose()


async def test_slow_owner_does_not_block_other() -> None:
    """B 的处理器永远挂着：A 提交后 1 秒内照样送到。"""
    storage = MemoryStorage()
    d = _make(storage, _Clock())
    never = asyncio.Event()
    a_got = asyncio.Event()

    async def handler(envelope: EventEnvelope) -> None:
        """B 挂住，A 立即记下。"""
        if envelope.owner_id == B.owner_id:
            await never.wait()
        a_got.set()

    d.on("test.Happened", handler, name="h")
    await commit(storage, B)
    await asyncio.sleep(0)
    await commit(storage, A)
    await asyncio.wait_for(a_got.wait(), 1.0)
    await asyncio.wait_for(d.aclose(), WAIT)


async def test_three_failures_then_success() -> None:
    """seq 1 前三次失败：退避 1、5、30 秒，按时钟重试，第四次成功后 2、3 依次送到。"""
    storage = MemoryStorage()
    clock = _Clock()
    d = _make(storage, clock)
    calls: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """seq 1 的前三次抛错。"""
        calls.append(envelope.seq)
        if envelope.seq == 1 and len(calls) <= 3:
            raise RuntimeError("boom")

    d.on("test.Happened", handler, name="h")
    await commit(storage, A, 3)
    await d.idle()
    for attempt, delay in [(1, 1), (2, 5), (3, 30)]:
        body = await _cursor(storage, "own_a", "h")
        assert body["attempts"] == attempt
        assert body["error_code"] == "RuntimeError"
        expected = clock.now + timedelta(seconds=delay)
        # 定宽 UTC 写法，与定时器、委托一致
        assert body["next_attempt_at"] == expected.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        assert d.stats()["blocked"] == 1
        clock.now += timedelta(seconds=3601)
        await d.retry_due()
        await asyncio.wait_for(d.idle(), WAIT)
    assert calls == [1, 1, 1, 1, 2, 3]
    body = await _cursor(storage, "own_a", "h")
    assert (body["attempts"], body["next_attempt_at"], body["error_code"]) == (0, None, None)
    assert dict(d.stats()) == {"delivered": 3, "failed": 3, "blocked": 0}
    await d.aclose()


async def test_commit_does_not_bypass_backoff() -> None:
    """失败后再提交、再对账，都不越过退避；时钟走过退避后由 ``retry_due`` 重送。"""
    storage = MemoryStorage()
    clock = _Clock()
    d = _make(storage, clock)
    calls: list[int] = []
    fail = [True]

    async def handler(envelope: EventEnvelope) -> None:
        """fail 为真就抛错。"""
        calls.append(envelope.seq)
        if fail[0]:
            raise ValueError("boom")

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await d.idle()
    await commit(storage, A)
    await d.reconcile()
    await d.retry_due()
    await d.idle()
    assert calls == [1]
    fail[0] = False
    clock.now += timedelta(seconds=1)
    await d.retry_due()
    await asyncio.wait_for(d.idle(), WAIT)
    assert calls == [1, 1, 2]
    await d.aclose()


async def test_retry_runs_on_timer_in_run_loop() -> None:
    """真时钟、退避 0.05 秒、每 0.02 秒一轮：工作者自己重试，1 秒内送到。"""
    storage = MemoryStorage()
    d = DurableDispatcher(storage, storage, issuer=FakeScopeIssuer(),
                          now=lambda: datetime.now(UTC), backoff=(0.05,), tick_seconds=0.02)
    done = asyncio.Event()
    calls: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """第一次抛错，之后成功。"""
        calls.append(envelope.seq)
        if len(calls) == 1:
            raise RuntimeError("boom")
        done.set()

    d.on("test.Happened", handler, name="h")
    worker = asyncio.create_task(d.run())
    await asyncio.sleep(0)
    await commit(storage, A)
    await asyncio.wait_for(done.wait(), 1.0)
    assert calls == [1, 1]
    await asyncio.wait_for(d.aclose(), WAIT)
    await asyncio.wait_for(worker, WAIT)


async def test_new_type_under_existing_name_gets_earlier_events() -> None:
    """老处理器名升级后多登记一种类型：该类型更早的事件补送，已送过的不重送。"""
    storage = MemoryStorage()
    seen: list[tuple[int, str]] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下 seq 与类型。"""
        seen.append((envelope.seq, envelope.type))

    first = _make(storage, _Clock())
    first.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await _linked(storage, A)
    await commit(storage, A)
    await first.idle()
    assert seen == [(1, "test.Happened"), (3, "test.Happened")]
    await first.aclose()

    second = _make(storage, _Clock())
    second.on("test.Happened", handler, name="h")
    second.on("test.Linked", handler, name="h")
    await second.reconcile()
    await asyncio.wait_for(second.idle(), WAIT)
    assert seen[2:] == [(2, "test.Linked")]
    body = await _cursor(storage, "own_a", "h")
    assert body["positions"] == {"test.Happened": 3, "test.Linked": 3}
    await second.aclose()


async def test_restart_resumes_from_cursor() -> None:
    """送完 3 条后重启：新分发器对账后不重送。"""
    storage = MemoryStorage()
    seen: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下 seq。"""
        seen.append(envelope.seq)

    first = _make(storage, _Clock())
    first.on("test.Happened", handler, name="h")
    await commit(storage, A, 3)
    await first.idle()
    await first.aclose()
    second = _make(storage, _Clock())
    second.on("test.Happened", handler, name="h")
    await second.reconcile()
    await asyncio.wait_for(second.idle(), WAIT)
    assert seen == [1, 2, 3]
    await second.aclose()


async def test_inactive_owner_skipped() -> None:
    """A 不是 active 时只送 B；恢复后对账把 A 的补上。"""
    storage = MemoryStorage()
    issuer = FakeScopeIssuer(inactive={"own_a"})
    d = _make(storage, _Clock(), issuer=issuer)
    seen: list[str] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下主人。"""
        seen.append(envelope.owner_id)

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await commit(storage, B)
    await asyncio.wait_for(d.idle(), WAIT)
    assert seen == ["own_b"]
    issuer.inactive.clear()
    await d.reconcile()
    await asyncio.wait_for(d.idle(), WAIT)
    assert seen == ["own_b", "own_a"]
    await d.aclose()


async def test_handler_gets_system_scope_actor_name() -> None:
    """处理器拿到的信封属于提交的主人；游标在系统作用域下读得到，别的主人读不到。"""
    storage = MemoryStorage()
    d = _make(storage, _Clock())
    owners: list[str] = []

    async def handler(envelope: EventEnvelope) -> None:
        """断言主人，并用处理器名签系统作用域读自己的东西。"""
        assert envelope.owner_id == A.owner_id
        owners.append(envelope.owner_id)
        own = system_scope(envelope.owner_id, "h")
        assert own.actor.id == "h"

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await asyncio.wait_for(d.idle(), WAIT)
    assert owners == ["own_a"]
    assert (await _cursor(storage, "own_a", "h"))["handler"] == "h"
    assert await storage.documents.get(B, CURSOR_COLLECTION, "h") is None
    await d.aclose()


async def test_registration_rules() -> None:
    """同名可处理多种类型；同名同类型重复登记抛错；``attach`` 重复调只挂一次。"""
    storage = MemoryStorage()
    d = _make(storage, _Clock())
    d.attach()
    calls: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下 seq。"""
        calls.append(envelope.seq)

    d.on("test.Happened", handler, name="h")
    d.on("test.Linked", handler, name="h")
    with pytest.raises(ValueError, match="h"):
        d.on("test.Linked", handler, name="h")
    await commit(storage, A)
    await asyncio.wait_for(d.idle(), WAIT)
    assert calls == [1]
    await d.aclose()


async def test_closed_dispatcher_does_nothing() -> None:
    """``aclose`` 之后：提交、对账、重试都不再送。"""
    storage = MemoryStorage()
    d = _make(storage, _Clock())
    calls: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下 seq。"""
        calls.append(envelope.seq)

    d.on("test.Happened", handler, name="h")
    await d.aclose()
    await commit(storage, A)
    await d.reconcile()
    await d.retry_due()
    await d.idle()
    assert calls == []


@pytest.mark.parametrize("backoff, attempts, expected", [
    ((1, 5, 30, 120, 600, 3600), 6, 3600),
    ((1, 5, 30, 120, 600, 3600), 9, 3600),
    ((1, 5), 1, 1),
])
async def test_backoff_caps_at_last(backoff: Sequence[float], attempts: int,
                                    expected: float) -> None:
    """第 n 次失败等 ``backoff[min(n, len) − 1]`` 秒，之后一直用最后一档。"""
    storage = MemoryStorage()
    clock = _Clock()
    d = _make(storage, clock, backoff=backoff)

    async def handler(envelope: EventEnvelope) -> None:
        """总是失败。"""
        raise RuntimeError("boom")

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await d.idle()
    for _ in range(attempts - 1):
        clock.now += timedelta(seconds=3601)
        await d.retry_due()
        await asyncio.wait_for(d.idle(), WAIT)
    body = await _cursor(storage, "own_a", "h")
    assert body["attempts"] == attempts
    assert body["next_attempt_at"] == (clock.now + timedelta(seconds=expected)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ")
    await d.aclose()


async def test_failure_log_has_no_exception_text(caplog: pytest.LogCaptureFixture) -> None:
    """处理器异常的消息可能带事件内容：日志（含 DEBUG 调用帧）里只有异常类名，没有消息。"""
    caplog.set_level(logging.DEBUG, logger="server.kernel.events.dispatcher")
    storage = MemoryStorage()
    d = _make(storage, _Clock())
    secret = "".join(["秘密", "内容"])  # 拼出来，免得调用帧里的源码行带上这串字

    async def handler(envelope: EventEnvelope) -> None:
        """抛出带「内容」的异常。"""
        raise ValueError(f"{secret} {envelope.payload}")

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await asyncio.wait_for(d.idle(), WAIT)
    assert "ValueError" in caplog.text
    assert secret not in caplog.text
    assert (await _cursor(storage, "own_a", "h"))["error_code"] == "ValueError"
    await d.aclose()


async def test_idle_returns_after_aclose_of_unstarted_task() -> None:
    """提交后立刻 ``aclose``（任务还没开始跑就被取消）：之后 ``idle`` 立即返回，不空转。"""
    storage = MemoryStorage()
    d = _make(storage, _Clock())

    async def handler(envelope: EventEnvelope) -> None:
        """什么都不做。"""

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await d.aclose()
    await asyncio.wait_for(d.idle(), 1.0)
    assert d.stats()["delivered"] == 0


async def test_success_clears_retry_hold() -> None:
    """失败后由重试送成功：不再算作停在退避里。"""
    storage = MemoryStorage()
    clock = _Clock()
    d = _make(storage, clock)
    fail = [True]

    async def handler(envelope: EventEnvelope) -> None:
        """fail 为真就抛错。"""
        if fail[0]:
            raise RuntimeError("boom")

    d.on("test.Happened", handler, name="h")
    await commit(storage, A)
    await asyncio.wait_for(d.idle(), WAIT)
    assert d.stats()["blocked"] == 1
    fail[0] = False
    clock.now += timedelta(seconds=2)
    await d.retry_due()
    await asyncio.wait_for(d.idle(), WAIT)
    assert d.stats()["blocked"] == 0
    await d.aclose()
