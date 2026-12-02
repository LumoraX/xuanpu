"""L3 真实现跑事件契约：``DurableDispatcher``（处理器）加 ``StreamSubscriber``（订阅）。

两者合成一条「总线」给 ``EventBusContract`` 用；内存与 SQLite 存储各一遍。``settle`` 是
「时间走过退避」：推进注入的时钟，再让到期的重试跑完。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.events.dispatcher import DurableDispatcher
from server.kernel.events.subscriber import StreamSubscriber
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.events_suite import EventBusContract
from tests.fakes.scope import FakeScopeIssuer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from pathlib import Path

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage


class _Bus:
    """订阅与处理器登记合在一起，给 ``EventBusContract`` 用。"""

    def __init__(self, dispatcher: DurableDispatcher, subscriber: StreamSubscriber) -> None:
        """记下分发器与订阅器。"""
        self.dispatcher = dispatcher
        self.subscriber = subscriber

    def subscribe(self, scope: Scope, *, after_seq: int) -> AsyncIterator[EventEnvelope]:
        """订阅交给 ``StreamSubscriber``。"""
        return self.subscriber.subscribe(scope, after_seq=after_seq)

    def on(self, type: str, handler: Callable[[EventEnvelope], Awaitable[None]], *,
           name: str) -> None:
        """处理器登记交给分发器。"""
        self.dispatcher.on(type, handler, name=name)


class _DurableBus(EventBusContract):
    """真分发器的造法：可控时钟，``settle`` 推进时钟后重试到期的。"""

    def make_bus(self, storage: Storage, issuer: ScopeIssuer) -> Any:
        """造分发器并挂上提交提示，订阅用 ``StreamSubscriber``。"""
        self.clock = [datetime(2026, 12, 1, tzinfo=UTC)]
        dispatcher = DurableDispatcher(storage, storage, issuer=issuer,  # type: ignore[arg-type]
                                       now=lambda: self.clock[0])
        dispatcher.attach()
        return _Bus(dispatcher, StreamSubscriber(storage))  # type: ignore[arg-type]

    async def settle(self, bus: Any) -> None:
        """「时间走过退避」：推进注入时钟，再重试到期的并等分发跑完。"""
        self.clock[0] += timedelta(seconds=3601)
        await bus.dispatcher.retry_due()
        await bus.dispatcher.idle()


class TestDurableBusMemory(_DurableBus):
    """内存存储上的真分发器。"""

    @pytest.fixture(autouse=True)
    async def _env(self) -> AsyncIterator[None]:
        """每条用例一个存储、一条总线；结束时关掉分发器。"""
        self.storage = await self.make_storage()
        self.bus = self.make_bus(self.storage, FakeScopeIssuer())
        yield
        await self.bus.dispatcher.aclose()


class TestDurableBusSqlite(_DurableBus):
    """SQLite 存储上的真分发器。"""

    @pytest.fixture(autouse=True)
    async def _env(self, tmp_path: Path) -> AsyncIterator[None]:
        """每条用例一个新库、一条总线；结束时关分发器与库。"""
        self.tmp = tmp_path
        self.storage = await self.make_storage()
        self.bus = self.make_bus(self.storage, FakeScopeIssuer())
        yield
        await self.bus.dispatcher.aclose()
        await self.storage.close()  # type: ignore[attr-defined]

    async def make_storage(self) -> Storage:
        """开一个新库。"""
        return await SqliteStorage.open(self.tmp / "x.db", blob_dir=self.tmp / "blobs")
