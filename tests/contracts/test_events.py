"""事件契约：类型登记、进程内订阅与处理器、假在线状态。

事件登记校验（未登记类型、payload 不合模型、按模型 JSON 形状落库）与 ``EventReader`` 的读取
在 ``storage_suite.py`` 里，三份存储都跑；订阅、处理器与在线状态的契约在 ``events_suite.py``，
这里让进程内假实现跑它们，另测类型登记与假实现自己的入口（重投、小页补发）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel, ConfigDict

from server.kernel.events.memory import InMemoryEventBus
from server.kernel.events.registry import UnknownEventType, event_type, registered
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.events_suite import (
    A,
    EventBusContract,
    PresenceContract,
    commit,
    take,
)
from tests.fakes.events import FakePresence, Happened
from tests.fakes.scope import FakeScopeIssuer

if TYPE_CHECKING:
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import PresenceTracker
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.ports import Storage

ISSUER = FakeScopeIssuer()
"""分发任务读日志用的假签发器。"""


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


# ---- 假实现跑契约 ----


class TestInMemoryEventBus(EventBusContract):
    """进程内总线过订阅与处理器契约。"""

    def make_bus(self, storage: Storage, issuer: ScopeIssuer) -> Any:
        """接在内存存储上的总线。"""
        assert isinstance(storage, MemoryStorage)
        return InMemoryEventBus(storage, issuer=issuer)

    async def settle(self, bus: Any) -> None:
        """等分发任务都跑完。"""
        await bus.idle()


class TestFakePresence(PresenceContract):
    """假在线状态过契约。"""

    def make_presence(self) -> PresenceTracker:
        """谁都没见过。"""
        return FakePresence()

    async def connect(self, presence: PresenceTracker, owner_id: str, at: datetime) -> None:
        """经测试入口打开页面。"""
        assert isinstance(presence, FakePresence)
        presence.connect(owner_id, at)

    async def disconnect(self, presence: PresenceTracker, owner_id: str, at: datetime) -> None:
        """经测试入口关掉页面。"""
        assert isinstance(presence, FakePresence)
        presence.disconnect(owner_id, at)


# ---- 假实现自己的入口 ----


async def test_subscribe_no_gap_across_small_replay_pages() -> None:
    """补发按两条一页、途中不断有新提交：收到的 seq 恰好连续，不丢不重。"""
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


async def test_fake_presence_initial_state() -> None:
    """假在线状态能带起始状态构造。"""
    seen = datetime(2026, 11, 30, 9, tzinfo=UTC)
    presence = FakePresence(online={"own_a"}, last_seen={"own_a": seen})
    assert (await presence.online(A), await presence.last_seen(A)) == (True, seen)
