"""``GovernanceService`` 的服务测试：留痕翻页不重不漏、``limit`` 边界。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.governance.adapters.documents import GovernanceDocuments
from server.contexts.governance.application.governance_service import GovernanceService
from server.contexts.governance.application.undo_service import GovernedUndo
from server.contexts.governance.domain.models import RecordItem
from server.kernel.commands import InMemoryCommandBus
from server.kernel.scope import Actor
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

A = scope_for("own_a")
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def _service(storage: MemoryStorage) -> GovernanceService:
    """造入口：撤回登记处用空命令总线（本文件不撤回）。"""
    bus = InMemoryCommandBus(TableGate(FakeBudget()))
    undo = GovernedUndo(storage=lambda: storage, bus=lambda: bus, clock=lambda: T0)
    return GovernanceService(storage=lambda: storage, undo=undo)


async def test_paging_120_records() -> None:
    """120 条（每 3 条同一时刻）每页 50 翻完：不重不漏，顺序是 ``(at, id)`` 倒序。"""
    storage = MemoryStorage()
    docs = GovernanceDocuments()
    expected: list[tuple[datetime, str]] = []
    async with storage.unit_of_work(A) as uow:
        for i in range(120):
            at = T0 + timedelta(minutes=i // 3)
            rid = f"rec_{i:03d}"
            expected.append((at, rid))
            await docs.append_record(uow, A, RecordItem(
                id=rid, at=at, actor=Actor("butler", "butler"), kind="outcome",
                action="act", summary="做了"))
    svc = _service(storage)
    got: list[str] = []
    after: str | None = None
    while page := await svc.records(A, after=after, limit=50):
        got.extend(r.id for r in page)
        after = page[-1].id
    assert got == [rid for _, rid in sorted(expected, reverse=True)]


@pytest.mark.parametrize("limit", [0, 201])
async def test_limit_bounds(limit: int) -> None:
    """``limit`` 不在 1 到 200 抛 ``ValueError``。"""
    with pytest.raises(ValueError, match="limit"):
        await _service(MemoryStorage()).records(A, limit=limit)
