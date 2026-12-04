"""久不回在 Postgres 上（文档的 ``$in``、按 ``draft_ref`` 查、比较交换、事件读写）：关键几步各跑一遍。

没有 Postgres 时跳过（``XUANPU_TEST_REQUIRE=postgres`` 时改成失败）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import anyio
import pytest

from server.contexts.governance.silence.application.watcher import SilenceWatcher
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scheduler import FakeClock
from tests.server.silence.fixtures import NOW, sh
from tests.server.silence.rig import OWNER, SilenceRig, make_rig

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

pytestmark = pytest.mark.postgres


@pytest.fixture
async def pg_rig(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[SilenceRig]:
    """独占 schema 的 Postgres 存储上的测试台。"""
    from tests.contracts.test_storage_postgres import pg_storage

    dsn: str = request.getfixturevalue("postgres_dsn")
    clock = FakeClock(NOW)
    async with pg_storage(dsn, tmp_path / "blobs") as (pg, _env):
        yield make_rig(storage=pg, clock=clock)


async def test_act_round_on_postgres(pg_rig: SilenceRig) -> None:
    """建盯守、提醒、到点照办、结果回报。"""
    rig = pg_rig
    d = await rig.decide()
    await rig.advance_to(sh(9, 13))
    assert len(rig.sent("decision")) == 1
    await rig.advance_to(sh(9, 15))
    assert len(await rig.events("governance.SilenceSettled")) == 1
    await rig.gate.record(OWNER, d.decision_id, outcome="done", receipt_ref=None)
    await rig.pump()
    assert len(rig.sent("result")) == 1
    assert (await rig.watch(d.decision_id)).state == "closed"


async def test_edit_lookup_and_concurrent_due_on_postgres(pg_rig: SilenceRig) -> None:
    """按拟稿号找到盯守记改稿；两个实例并发处理同一到点只结算一次、回报一次。"""
    rig = pg_rig
    d = await rig.decide()
    async with rig.storage.unit_of_work(OWNER) as uow:
        uow.events.append("outbound.DraftEdited", {"draft_id": "drf_1", "version": 2,
                                                   "by": "butler"}, label=OWNER_LABEL)
    await rig.pump()
    assert (await rig.watch(d.decision_id)).butler_edited
    await rig.clock.advance((sh(9, 15) - rig.clock.now).total_seconds())
    fired = [e for e in await rig.storage.read(OWNER, after_seq=rig.seen)
             if e.type == "workflow.TimerFired" and e.payload["topic"].endswith("due")]
    async with anyio.create_task_group() as tg:
        tg.start_soon(SilenceWatcher(rig.deps), fired[0])
        tg.start_soon(SilenceWatcher(rig.deps), fired[0])
    assert len(await rig.events("governance.SilenceSettled")) == 1
    assert len(rig.sent("result")) == 1
    await rig.watcher.reconcile_all()
    assert len(rig.sent("result")) == 1
