"""L3 真实现 ``CommissionService`` 跑委托契约。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.commission.application.service import CommissionService
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.commission_suite import T0, CommissionContract
from tests.fakes.scheduler import FakeClock, FakeScheduler

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.steward.commission.api import CommissionApi


class TestCommissionService(CommissionContract):
    """内存存储上的真委托服务。"""

    def make_commission(self, clock: Callable[[], datetime]) -> CommissionApi:
        """造服务：假定时器与存储同源。"""
        storage = MemoryStorage(clock=clock)
        return CommissionService(storage, FakeScheduler(FakeClock(T0), storage), now=clock)
