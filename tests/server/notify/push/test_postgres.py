"""推送在 Postgres 上（订阅的按时间排序、投递记录的 ``$gte`` 查询、回执的比较交换）：关键几步各跑一遍。

没有 Postgres 时跳过（``XUANPU_TEST_REQUIRE=postgres`` 时改成失败）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.config_sections.v2_push import PushSection
from server.kernel.notify.notifier import DELIVERY
from server.kernel.notify.push.receipts import latency_report, record_receipt
from tests.fakes.scheduler import FakeClock
from tests.server.notify.push.conftest import FCM, MOZ, START, A, build_push_world, note

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.server.notify.push.conftest import PushWorld

pytestmark = pytest.mark.postgres


@pytest.fixture
async def pg_world(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[PushWorld]:
    """独占 schema 的 Postgres 存储上的推送世界（每小时上限 2 条）。"""
    from tests.contracts.test_storage_postgres import pg_storage

    dsn: str = request.getfixturevalue("postgres_dsn")
    async with pg_storage(dsn, tmp_path / "blobs") as (pg, _env):
        yield await build_push_world(section=PushSection(max_per_hour=2), storage=pg,
                                     clock=FakeClock(START))


async def test_push_round_on_postgres(pg_world: PushWorld) -> None:
    """登记两台、一台 503 一台 201 → done；回执记一次；上限：一小时内第 3 条 rate_limited；删一台。"""
    pw = pg_world
    flaky, flaky_id = await pw.subscribe(FCM + "pg1")
    _, ok_id = await pw.subscribe(MOZ + "pg2")
    again = await pw.push.subscriptions.register(
        A, endpoint=flaky.endpoint, p256dh=flaky.p256dh, auth=flaky.auth, ua_hint=None)
    assert not again.created and again.subscription_id == flaky_id
    pw.service.replies[flaky.endpoint] = [503]
    first = await pw.notifier.notify(A, note(ref="dec_pg1"))
    await pw.advance(0)
    did = f"{first.notification_id}:web_push"
    body = await pw.doc(DELIVERY, did)
    assert body["state"] == "done" and body["targets"][ok_id]["state"] == "ok"
    await pw.clock.advance(2)
    assert await record_receipt(pw.storage, A, did, ok_id, pw.clock.now) is True
    assert await record_receipt(pw.storage, A, did, ok_id, pw.clock.now) is False
    report = await latency_report(pw.storage, A, START - timedelta(minutes=1))
    assert report["count"] == 2 and report["within_60s"] == 1
    for i in range(2):
        await pw.notifier.notify(A, note("reminder", ref=f"rem_pg{i}"))
    await pw.advance(0)
    finished = await pw.events("notify.DeliveryFinished")
    assert [f["error_code"] for f in finished][-1] == "rate_limited"
    assert await pw.push.subscriptions.remove(A, flaky_id, "owner") is True
    assert [d.id for d in await pw.push.subscriptions.list(A)] == [ok_id]
