"""到达回执与 A9 的量法（N6 设计稿第 5.9 节，验收 12）。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.kernel.errors import NotFoundError
from server.kernel.events.clock import format_utc
from server.kernel.notify.delivery import merge_receipts
from server.kernel.notify.notifier import DELIVERY
from server.kernel.notify.push.receipts import latency_from, latency_report, record_receipt
from tests.server.notify.push.conftest import FCM, START, A, B, build_push_world, note

if TYPE_CHECKING:
    from tests.server.notify.push.conftest import PushWorld


async def test_receipt_recorded_once_server_clock(pw: PushWorld) -> None:
    """回执记 ``received_at``（服务端时钟）；重复只记第一次；别的主人、别的订阅号 404。"""
    _, sid = await pw.subscribe(FCM + "c")
    outcome = await pw.notifier.notify(A, note())
    await pw.advance(0)
    did = f"{outcome.notification_id}:web_push"
    await pw.clock.advance(3)
    assert await record_receipt(pw.storage, A, did, sid, pw.clock.now) is True
    await pw.clock.advance(5)
    assert await record_receipt(pw.storage, A, did, sid, pw.clock.now) is False
    body = await pw.doc(DELIVERY, did)
    assert body["targets"][sid]["received_at"] == format_utc(START + timedelta(seconds=3))
    with pytest.raises(NotFoundError):
        await record_receipt(pw.storage, B, did, sid, pw.clock.now)
    with pytest.raises(NotFoundError):
        await record_receipt(pw.storage, A, did, "psub_other", pw.clock.now)
    with pytest.raises(NotFoundError):
        await record_receipt(pw.storage, A, f"{outcome.notification_id}:email", sid, pw.clock.now)


async def test_report_from_real_delivery(pw: PushWorld) -> None:
    """一条真投递的报告：排队、服务端都是 0 秒，回执在 3 秒后。"""
    _, sid = await pw.subscribe(FCM + "c")
    outcome = await pw.notifier.notify(A, note())
    await pw.advance(0)
    await pw.clock.advance(3)
    await record_receipt(pw.storage, A, f"{outcome.notification_id}:web_push", sid, pw.clock.now)
    report = await latency_report(pw.storage, A, START - timedelta(hours=1))
    assert report["count"] == 1 and report["within_60s"] == 1 and report["p95"] == 3.0
    assert report["by_leg"]["queue"]["p50"] == 0.0
    assert report["by_leg"]["push_service"]["p95"] == 3.0


def _delivery(i: int, received: float | None) -> dict[str, Any]:
    """造一条投递：第 i 条在 ``START + i`` 分钟投出，1 秒后开始发、2 秒后被接收。"""
    posted = START + timedelta(minutes=i)
    target: dict[str, Any] = {
        "state": "ok", "accepted_at": format_utc(posted + timedelta(seconds=2)),
        "received_at": None if received is None else format_utc(
            posted + timedelta(seconds=received))}
    return {"channel": "web_push", "posted_at": format_utc(posted),
            "started_at": format_utc(posted + timedelta(seconds=1)),
            "targets": {"psub_1": target}}


def test_latency_matches_hand_count() -> None:
    """20 条造好的投递：17 条 ≤ 60 秒、2 条超、1 条没回执（算超时）；p50/p95 只算有回执的。"""
    received = [5.0 * (i + 1) for i in range(12)]  # 5..60
    received += [10.0, 20.0, 30.0, 40.0, 50.0]  # 再 5 条都在 60 内
    received += [61.0, 300.0]
    rows = [_delivery(i, r) for i, r in enumerate(received)] + [_delivery(19, None)]
    rows.append({"channel": "web_push", "posted_at": None, "targets": {"x": {}}})  # 合并批不计
    report = latency_from(rows)
    assert report["count"] == 20 and report["within_60s"] == 17
    ordered = sorted(received)
    assert report["p50"] == ordered[9]  # 19 个值，最近秩 ceil(9.5)=10
    assert report["p95"] == ordered[18]  # ceil(18.05)=19
    assert report["by_leg"]["queue"] == {"p50": 1.0, "p95": 1.0}
    assert report["by_leg"]["server"] == {"p50": 1.0, "p95": 1.0}


def test_merge_receipts_keeps_early_receipt() -> None:
    """收口时并进发的同时到的回执，不被这次算出的空值盖掉。"""
    mine = {"s1": {"state": "ok", "accepted_at": "t1", "received_at": None}}
    stored = {"s1": {"state": "pending", "accepted_at": None, "received_at": "t2"}}
    assert merge_receipts(mine, stored)["s1"] == {"state": "ok", "accepted_at": "t1",
                                                  "received_at": "t2"}


class ReceiptFirst(httpx.AsyncBaseTransport):
    """推送服务收下的同时浏览器的回执就到了：先记回执，再回 201。"""

    def __init__(self) -> None:
        """回执要记到哪条投递、哪台，测试造好世界后填。"""
        self.world: PushWorld | None = None
        self.delivery_id = ""
        self.sid = ""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """记回执（同一份存储，等同另一个请求），再回 201。"""
        assert self.world is not None
        assert await record_receipt(self.world.storage, A, self.delivery_id, self.sid,
                                    self.world.clock.now) is True
        return httpx.Response(201)


async def test_receipt_during_send_survives_close() -> None:
    """回执先于收口到：发出前投递记录里已有这台（能认），收口不丢它、也不因版本冲突失败。"""
    transport = ReceiptFirst()
    pw = await build_push_world(transport=transport)
    _, sid = await pw.subscribe(FCM + "fast")
    outcome = await pw.notifier.notify(A, note())
    transport.world, transport.sid = pw, sid
    transport.delivery_id = f"{outcome.notification_id}:web_push"
    await pw.advance(0)
    body = await pw.doc(DELIVERY, transport.delivery_id)
    assert body["state"] == "done"
    assert body["targets"][sid]["received_at"] == format_utc(START)
    assert body["targets"][sid]["accepted_at"] == format_utc(START)
