"""事务测试的夹具：每条用例一个新的 ``Harness``。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.server.agenda.harness import Harness

if TYPE_CHECKING:
    from collections.abc import AsyncIterator


@pytest.fixture
async def h() -> AsyncIterator[Harness]:
    """造一套接好的假端口；用例结束时关掉事件总线的分发任务。"""
    harness = Harness()
    try:
        yield harness
    finally:
        await harness.events.aclose()
