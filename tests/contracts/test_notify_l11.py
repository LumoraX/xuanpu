"""L11 的真实现 ``OwnerNotifier`` 过通知契约（``NotifierContract``）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.notify import events as _events  # noqa: F401 —— 导入即登记 notify.*
from server.kernel.notify.notifier import OwnerNotifier
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.notify_suite import NotifierContract
from tests.fakes.events import FakePresence
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeScheduler

if TYPE_CHECKING:
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from tests.fakes.scheduler import FakeClock


class TestOwnerNotifier(NotifierContract):
    """``OwnerNotifier``（内存存储、假定时器、没配发信）过通知契约。"""

    def make_notifier(self, clock: FakeClock, profiles: OwnerProfiles) -> Notifier:
        """默认设置的真通知线。"""
        storage = MemoryStorage(clock=lambda: clock.now)
        return OwnerNotifier(storage=storage, profiles=profiles, budget=FakeBudget(),
                             presence=FakePresence(), scheduler=FakeScheduler(clock, storage),
                             sources=None, email_configured=False, now=lambda: clock.now)
