"""事件契约：类型登记、进程内订阅与处理器、假在线状态。

事件登记校验（未登记类型、payload 不合模型、按模型 JSON 形状落库）与 ``EventReader`` 的读取
在 ``storage_suite.py`` 里，三份存储都跑；这里只测与存储实现无关的部分，用内存存储。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from pydantic import BaseModel, ConfigDict

from server.kernel.events.memory import InMemoryEventBus
from server.kernel.events.registry import UnknownEventType, event_type, registered
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.storage_suite import A, B
from tests.fakes.events import FakePresence, Happened
from tests.fakes.scope import FakeScopeIssuer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Scope

ISSUER = FakeScopeIssuer()
"""分发任务读日志用的假签发器。"""

WAIT = 2.0
"""等异步结果的上限（秒）；正常情况远用不到，只防用例挂住。"""


async def commit(storage: MemoryStorage, scope: Scope, n: int = 1, k: int = 0) -> None:
    """一个事务里提交 n 条 ``test.Happened``。"""
    async with storage.unit_of_work(scope) as uow:
        for _ in range(n):
            uow.events.append("test.Happened", {"k": k}, label=OWNER_LABEL)


async def take(stream: AsyncIterator[EventEnvelope], n: int) -> list[int]:
    """从订阅里取 n 条，返回它们的 seq。"""
    return [(await asyncio.wait_for(anext(stream), WAIT)).seq for _ in range(n)]


# ---- 类型登记 ----


def test_registered_returns_model() -> None:
    """登记过的名字查得到模型；同一个模型重复登记不报错。"""
    assert registered("test.Happened") is Happened
    assert event_type("test.Happened")(Happened) is Happened


def test_unregistered_type_rejected() -> None:
    """没登记的名字抛 ``UnknownEventType``。"""
    with pytest.raises(UnknownEventType, match="nope.X"):
        registered("nope.X")


def test_same_name_different_model_rejected() -> None:
    """同名换一个模型再登记抛错，不悄悄覆盖。"""

    class Other(BaseModel):
        """另一个模型。"""

        model_config = ConfigDict(extra="forbid")

    with pytest.raises(ValueError, match="已登记"):
        event_type("test.Happened")(Other)
    assert registered("test.Happened") is Happened


@pytest.mark.parametrize("bad", ["Happened", "test.happened", "Test.Happened", "a.b.C", ""])
def test_malformed_name_rejected(bad: str) -> None:
    """名字必须形如 ``<上下文>.<事件名>``。"""

    class Some(BaseModel):
        """随便一个模型。"""

        model_config = ConfigDict(extra="forbid")

    with pytest.raises(ValueError, match="事件"):
        event_type(bad)(Some)


@pytest.mark.parametrize("extra", [None, "ignore", "allow"])
def test_model_without_forbid_rejected(extra: str | None) -> None:
    """extra 不是 forbid（默认与 ignore 会丢字段，allow 让没校验的字段落库）：登记时拒绝。"""
    config = ConfigDict() if extra is None else ConfigDict(extra=extra)  # type: ignore[typeddict-item]

    class Lenient(BaseModel):
        """extra 不是 forbid 的模型。"""

        model_config = config
        x: int = 0

    with pytest.raises(TypeError, match='extra="forbid"'):
        event_type("test.LenientOne")(Lenient)
    with pytest.raises(UnknownEventType):
        registered("test.LenientOne")


# ---- 订阅 ----


async def test_subscribe_replays_then_streams() -> None:
    """after_seq=2：先补发 3..5，再实时推新提交的 6；断开后带 6 重连，接着收 7。"""
    storage = MemoryStorage()
    bus = InMemoryEventBus(storage, issuer=ISSUER)
    await commit(storage, A, 5)
    stream = bus.subscribe(A, after_seq=2)
    assert await take(stream, 3) == [3, 4, 5]
    pending = asyncio.ensure_future(take(stream, 1))
    await asyncio.sleep(0)
    await commit(storage, A)
    assert await pending == [6]
    await stream.aclose()  # type: ignore[attr-defined]
    await commit(storage, A)
    again = bus.subscribe(A, after_seq=6)
    assert await take(again, 1) == [7]
    await again.aclose()  # type: ignore[attr-defined]


async def test_subscribe_no_gap_or_dup_across_replay_boundary() -> None:
    """补发途中不断有新提交：收到的 seq 恰好连续，不丢不重。"""
    storage = MemoryStorage()
    bus = InMemoryEventBus(storage, issuer=ISSUER, page_size=2)
    await commit(storage, A, 3)
    stream = bus.subscribe(A, after_seq=0)
    got: list[int] = []
    for _ in range(4):
        got += await take(stream, 1)
        await commit(storage, A)
    got += await take(stream, 3)
    assert got == list(range(1, 8))
    await stream.aclose()  # type: ignore[attr-defined]


async def test_subscribe_is_owner_scoped() -> None:
    """订阅 B 收不到 A 的事件。"""
    storage = MemoryStorage()
    bus = InMemoryEventBus(storage, issuer=ISSUER)
    stream = bus.subscribe(B, after_seq=0)
    pending = asyncio.ensure_future(take(stream, 1))
    await commit(storage, A, 3)
    await commit(storage, B)
    [seq] = await pending
    assert seq == 1
    await stream.aclose()  # type: ignore[attr-defined]


# ---- 处理器 ----


async def test_handler_dedup_by_event_id() -> None:
    """同一事件投两次（重复的提交提示、游标回绕后重投），handler 只执行一次。"""
    storage = MemoryStorage()
    bus = InMemoryEventBus(storage, issuer=ISSUER)
    seen: list[str] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下收到的事件 id。"""
        seen.append(envelope.event_id)

    bus.on("test.Happened", handler, name="h")
    await commit(storage, A)
    storage.notify(A.owner_id, 1)
    await bus.idle()
    bus.redeliver(A.owner_id, after_seq=0)
    await bus.idle()
    assert len(seen) == 1


async def test_handler_order_within_owner() -> None:
    """同一主人的事件按 seq 顺序交给 handler，前一条处理完才给下一条；只收登记的类型。"""
    storage = MemoryStorage()
    bus = InMemoryEventBus(storage, issuer=ISSUER)
    seen: list[tuple[str, int]] = []

    async def handler(envelope: EventEnvelope) -> None:
        """处理得慢一点，看顺序会不会乱。"""
        await asyncio.sleep(0.001 * (5 - envelope.seq % 5))
        seen.append((envelope.owner_id, envelope.seq))

    bus.on("test.Happened", handler, name="h")
    for _ in range(5):
        await commit(storage, A)
        await commit(storage, B)
    async with storage.unit_of_work(A) as uow:
        uow.events.append("test.Linked", {"todo_id": "t"}, label=OWNER_LABEL)
    await bus.idle()
    assert [s for o, s in seen if o == A.owner_id] == [1, 2, 3, 4, 5]
    assert [s for o, s in seen if o == B.owner_id] == [1, 2, 3, 4, 5]


async def test_failing_handler_retried_never_skipped() -> None:
    """handler 在某条事件上失败：停在那条，后面的先不给；下次提交时从那条重试，不跳过。"""
    storage = MemoryStorage()
    bus = InMemoryEventBus(storage, issuer=ISSUER)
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

    bus.on("test.Happened", flaky, name="flaky")
    bus.on("test.Happened", steady, name="steady")
    await commit(storage, A, 3)
    await bus.idle()
    assert (seen, other) == ([1], [1, 2, 3])
    fail.clear()
    await commit(storage, A)
    await bus.idle()
    assert (seen, other) == ([1, 2, 3, 4], [1, 2, 3, 4])


async def test_handler_registration_checks() -> None:
    """没登记的类型、同一名字对同一类型登记两次都报错。"""
    bus = InMemoryEventBus(MemoryStorage(), issuer=ISSUER)

    async def handler(envelope: EventEnvelope) -> None:
        """什么都不做。"""

    with pytest.raises(UnknownEventType):
        bus.on("nope.X", handler, name="h")
    bus.on("test.Happened", handler, name="h")
    with pytest.raises(ValueError, match="h"):
        bus.on("test.Happened", handler, name="h")


async def test_late_handler_gets_earlier_events() -> None:
    """至少一次：handler 登记之前已提交的事件，下次分发时也会交给它。"""
    storage = MemoryStorage()
    bus = InMemoryEventBus(storage, issuer=ISSUER)
    await commit(storage, A, 2)
    seen: list[int] = []

    async def handler(envelope: EventEnvelope) -> None:
        """记下 seq。"""
        seen.append(envelope.seq)

    bus.on("test.Happened", handler, name="late")
    await commit(storage, A)
    await bus.idle()
    assert seen == [1, 2, 3]


# ---- 在线状态 ----


async def test_fake_presence() -> None:
    """online / last_seen 按主人分开。"""
    t1 = datetime(2026, 11, 30, 9, tzinfo=UTC)
    t2 = datetime(2026, 11, 30, 10, tzinfo=UTC)
    presence = FakePresence(online={"own_a"}, last_seen={"own_a": t1})
    assert await presence.online(A) is True
    assert await presence.online(B) is False
    assert await presence.last_seen(A) == t1
    assert await presence.last_seen(B) is None
    presence.connect("own_b", t2)
    presence.disconnect("own_a", t2)
    assert (await presence.online(A), await presence.online(B)) == (False, True)
    assert await presence.last_seen(A) == t2
    assert await presence.last_seen(B) == t2
