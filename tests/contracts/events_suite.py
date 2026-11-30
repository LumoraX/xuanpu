"""事件订阅、处理器登记与在线状态的契约（规范第 4 节）：进程内假实现与 L3 的真实现都过同一套。

用法：

- ``EventBusContract``：实现 ``make_bus(storage, issuer)``（造一个同时满足 ``EventSubscriber`` 与
  ``EventHandlerRegistry`` 的总线，读这个存储的事件、处理器的作用域经 ``issuer`` 签发）与
  ``settle(bus)``（等到已提交的事件都交给处理器、处理器都跑完）；存储默认是内存版，可覆盖
  ``make_storage``；
- ``PresenceContract``：实现 ``make_presence()``、``connect(presence, owner_id, at)``、
  ``disconnect(presence, owner_id, at)``（真实现按自己的办法模拟页面开、关）。

用例用到测试专用的事件类型 ``test.Happened``、``test.Linked``（``tests/fakes/events.py``）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.events.registry import UnknownEventType
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.events import Happened as _Happened  # noqa: F401  导入即登记测试事件
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import PresenceTracker
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

A = scope_for("own_a")
B = scope_for("own_b")
WAIT = 2.0
"""等异步结果的上限（秒）；正常情况远用不到，只防用例挂住。"""


async def commit(storage: Storage, scope: Scope, n: int = 1, k: int = 0) -> None:
    """一个事务里提交 n 条 ``test.Happened``。"""
    async with storage.unit_of_work(scope) as uow:
        for _ in range(n):
            uow.events.append("test.Happened", {"k": k}, label=OWNER_LABEL)


async def take(stream: AsyncIterator[EventEnvelope], n: int) -> list[int]:
    """从订阅里取 n 条，返回它们的 seq。"""
    return [(await asyncio.wait_for(anext(stream), WAIT)).seq for _ in range(n)]


class EventBusContract:
    """``EventSubscriber`` 与 ``EventHandlerRegistry`` 的契约用例。"""

    async def make_storage(self) -> Storage:
        """造一个空存储；默认内存版。"""
        return MemoryStorage()

    def make_bus(self, storage: Storage, issuer: ScopeIssuer) -> Any:
        """造总线（订阅 + 处理器登记）。"""
        raise NotImplementedError

    async def settle(self, bus: Any) -> None:
        """等到已提交的事件都交给处理器、处理器都跑完。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    async def _env(self) -> None:
        """每条用例一个存储、一条总线。"""
        self.storage = await self.make_storage()
        self.bus = self.make_bus(self.storage, FakeScopeIssuer())

    async def test_subscribe_replays_then_streams(self) -> None:
        """after_seq=2：先补发 3..5，再实时推新提交的 6；断开后带 6 重连，接着收 7。"""
        await commit(self.storage, A, 5)
        stream = self.bus.subscribe(A, after_seq=2)
        assert await take(stream, 3) == [3, 4, 5]
        pending = asyncio.ensure_future(take(stream, 1))
        await asyncio.sleep(0)
        await commit(self.storage, A)
        assert await pending == [6]
        await stream.aclose()
        await commit(self.storage, A)
        again = self.bus.subscribe(A, after_seq=6)
        assert await take(again, 1) == [7]
        await again.aclose()

    async def test_subscribe_no_gap_or_dup_while_committing(self) -> None:
        """补发途中不断有新提交：收到的 seq 恰好连续，不丢不重。"""
        await commit(self.storage, A, 3)
        stream = self.bus.subscribe(A, after_seq=0)
        got: list[int] = []
        for _ in range(4):
            got += await take(stream, 1)
            await commit(self.storage, A)
        got += await take(stream, 3)
        assert got == list(range(1, 8))
        await stream.aclose()

    async def test_subscribe_is_owner_scoped(self) -> None:
        """订阅 B 收不到 A 的事件。"""
        stream = self.bus.subscribe(B, after_seq=0)
        pending = asyncio.ensure_future(take(stream, 1))
        await commit(self.storage, A, 3)
        await commit(self.storage, B)
        assert await pending == [1]
        await stream.aclose()

    async def test_handler_order_within_owner(self) -> None:
        """同一主人的事件按 seq 顺序交给 handler，前一条处理完才给下一条；只收登记的类型。"""
        seen: list[tuple[str, int]] = []

        async def handler(envelope: EventEnvelope) -> None:
            """处理得慢一点，看顺序会不会乱。"""
            await asyncio.sleep(0.001 * (5 - envelope.seq % 5))
            seen.append((envelope.owner_id, envelope.seq))

        self.bus.on("test.Happened", handler, name="h")
        for _ in range(5):
            await commit(self.storage, A)
            await commit(self.storage, B)
        async with self.storage.unit_of_work(A) as uow:
            uow.events.append("test.Linked", {"todo_id": "t"}, label=OWNER_LABEL)
        await self.settle(self.bus)
        assert [s for o, s in seen if o == A.owner_id] == [1, 2, 3, 4, 5]
        assert [s for o, s in seen if o == B.owner_id] == [1, 2, 3, 4, 5]

    async def test_failing_handler_retried_never_skipped(self) -> None:
        """handler 在某条上失败：停在那条，后面的先不给它；之后从那条重试，不跳过；别的 handler 不受连累。"""
        seen: list[int] = []
        other: list[int] = []
        fail = {2}

        async def flaky(envelope: EventEnvelope) -> None:
            """seq 在 fail 里就抛错。"""
            if envelope.seq in fail:
                raise RuntimeError("boom")
            seen.append(envelope.seq)

        async def steady(envelope: EventEnvelope) -> None:
            """总是成功。"""
            other.append(envelope.seq)

        self.bus.on("test.Happened", flaky, name="flaky")
        self.bus.on("test.Happened", steady, name="steady")
        await commit(self.storage, A, 3)
        await self.settle(self.bus)
        assert (seen, other) == ([1], [1, 2, 3])
        fail.clear()
        await commit(self.storage, A)
        await self.settle(self.bus)
        assert (seen, other) == ([1, 2, 3, 4], [1, 2, 3, 4])

    async def test_handler_registration_checks(self) -> None:
        """没登记的类型、同一名字对同一类型登记两次都报错。"""

        async def handler(envelope: EventEnvelope) -> None:
            """什么都不做。"""

        with pytest.raises(UnknownEventType):
            self.bus.on("nope.X", handler, name="h")
        self.bus.on("test.Happened", handler, name="h")
        with pytest.raises(ValueError, match="h"):
            self.bus.on("test.Happened", handler, name="h")

    async def test_late_handler_gets_earlier_events(self) -> None:
        """至少一次：handler 登记之前已提交的事件，之后也会交给它。"""
        await commit(self.storage, A, 2)
        seen: list[int] = []

        async def handler(envelope: EventEnvelope) -> None:
            """记下 seq。"""
            seen.append(envelope.seq)

        self.bus.on("test.Happened", handler, name="late")
        await commit(self.storage, A)
        await self.settle(self.bus)
        assert seen == [1, 2, 3]


class PresenceContract:
    """``PresenceTracker`` 的契约用例。"""

    def make_presence(self) -> PresenceTracker:
        """造一个谁都没见过的在线状态。"""
        raise NotImplementedError

    async def connect(self, presence: PresenceTracker, owner_id: str, at: datetime) -> None:
        """让主人在 ``at`` 打开页面。"""
        raise NotImplementedError

    async def disconnect(self, presence: PresenceTracker, owner_id: str, at: datetime) -> None:
        """让主人在 ``at`` 关掉页面。"""
        raise NotImplementedError

    async def test_online_and_last_seen_per_owner(self) -> None:
        """online / last_seen 按主人分开；没见过的是离线、None。"""
        t1 = datetime(2026, 11, 30, 9, tzinfo=UTC)
        t2 = datetime(2026, 11, 30, 10, tzinfo=UTC)
        presence = self.make_presence()
        assert (await presence.online(A), await presence.last_seen(A)) == (False, None)
        await self.connect(presence, "own_a", t1)
        assert (await presence.online(A), await presence.online(B)) == (True, False)
        assert (await presence.last_seen(A), await presence.last_seen(B)) == (t1, None)
        await self.connect(presence, "own_b", t2)
        await self.disconnect(presence, "own_a", t2)
        assert (await presence.online(A), await presence.online(B)) == (False, True)
        assert (await presence.last_seen(A), await presence.last_seen(B)) == (t2, t2)
