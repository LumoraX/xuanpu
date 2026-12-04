"""L11 的真实现 ``OwnerNotifier`` 过通知契约（``NotifierContract``，第 3 波另混入 ``NotifierV2Contract``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.notify import events as _events  # noqa: F401 —— 导入即登记 notify.*
from server.kernel.notify.notifier import OwnerNotifier
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.notify_suite import NotifierContract, NotifierV2Contract
from tests.fakes.events import FakePresence
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeScheduler

if TYPE_CHECKING:
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from tests.fakes.scheduler import FakeClock


class TestOwnerNotifier(NotifierContract, NotifierV2Contract):
    """``OwnerNotifier``（内存存储、假定时器、没配发信）过通知契约与第 3 波的混入用例（N6）。"""

    storage: MemoryStorage

    def make_notifier(self, clock: FakeClock, profiles: OwnerProfiles) -> Notifier:
        """默认设置的真通知线。"""
        storage = self.storage = MemoryStorage(clock=lambda: clock.now)
        return OwnerNotifier(storage=storage, profiles=profiles, budget=FakeBudget(),
                             presence=FakePresence(), scheduler=FakeScheduler(clock, storage),
                             sources=None, email_configured=False, now=lambda: clock.now)

    async def merged_events(self, notifier: Notifier, scope: Scope) -> int:
        """这位主人 ``notify.NotificationMerged`` 的条数（读同一份内存存储）。"""
        return len(await self.storage.read(scope, types={"notify.NotificationMerged"}))
