"""通知线测试的共用夹具：可控时钟、内存存储、主人资料、预算、在线、定时器与来源目录。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.kernel.notify import events as _events  # noqa: F401 —— 导入即登记 notify.*
from server.kernel.notify.inbox import Inbox
from server.kernel.notify.notifier import OwnerNotifier
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.events import FakePresence
from tests.fakes.models import FakeBudget
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeSourceDirectory

if TYPE_CHECKING:
    from typing import Any

    from server.kernel.scope import Scope

START = datetime(2026, 12, 1, 2, tzinfo=UTC)
"""上海时间 2026-12-01 10:00。"""
HOUR = 3600.0
A = scope_for("own_a")
B = scope_for("own_b")


@dataclass
class World:
    """一套接好的通知线：真 ``OwnerNotifier`` 加别的线的假实现。"""

    clock: FakeClock
    storage: MemoryStorage
    profiles: FakeOwnerProfiles
    budget: FakeBudget
    presence: FakePresence
    scheduler: FakeScheduler
    sources: FakeSourceDirectory
    notifier: OwnerNotifier
    inbox: Inbox

    async def events(self, scope: Scope, type: str) -> list[dict[str, Any]]:
        """这位主人某类事件的载荷，按 seq。"""
        return [e.payload for e in await self.storage.read(scope, types={type})]

    async def doc(self, scope: Scope, collection: str, id: str) -> dict[str, Any]:
        """取一条文档的正文；没有就失败。"""
        found = await self.storage.documents.get(scope, collection, id)
        assert found is not None, f"{collection}/{id} 不存在"
        return found.body


def build_world(*, email_configured: bool = True) -> World:
    """造一套世界：A 在上海、邮箱 a@example.com；B 在纽约、邮箱 b@example.com；都离线。"""
    clock = FakeClock(START)
    storage = MemoryStorage(clock=lambda: clock.now)
    profiles = FakeOwnerProfiles()
    profiles.set("own_a", email="a@example.com")
    profiles.set("own_b", email="b@example.com", timezone="America/New_York")
    budget = FakeBudget()
    presence = FakePresence()
    scheduler = FakeScheduler(clock, storage)
    sources = FakeSourceDirectory()
    notifier = OwnerNotifier(storage=storage, profiles=profiles, budget=budget,
                             presence=presence, scheduler=scheduler, sources=sources,
                             email_configured=email_configured, now=lambda: clock.now)
    return World(clock, storage, profiles, budget, presence, scheduler, sources, notifier,
                 Inbox(storage))


@pytest.fixture
def nw() -> World:
    """默认世界（配了发信）。"""
    return build_world()


@pytest.fixture(autouse=True)
def _daytime_composition_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """经 ``compose_all`` 装出来的真通知模块用墙上时间；钉在主人当地白天（上海 10:00）。

    不钉的话，用例在上海时间 22:00–08:00 跑会落进静默时段，打断类通知也被攒着，结果随钟点变。
    """
    import server.composition.notify as notify_composition

    monkeypatch.setattr(notify_composition, "utc_now", lambda: START)
