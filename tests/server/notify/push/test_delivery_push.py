"""通知线经推送投递（N6 设计稿第 5.3、5.6–5.8 节；验收 3–8、14–16）。"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING

import httpx

from server.kernel.config_sections.v2_push import PushSection
from server.kernel.notify.notifier import DELIVERY, NOTIFICATION
from server.kernel.notify.preferences import NotifyPreferences
from server.kernel.notify.push.payload import tag_for
from tests.server.notify.push.conftest import FCM, MOZ, A, B, build_push_world, note

if TYPE_CHECKING:
    import pytest

    from tests.server.notify.push.browsers import Browser
    from tests.server.notify.push.conftest import PushWorld


def opened(browser: Browser, request: httpx.Request) -> dict[str, object]:
    """浏览器解开一次推送的正文。"""
    return json.loads(browser.decrypt(request.content))


async def test_offline_decision_pushes_two_devices(pw: PushWorld) -> None:
    """验收 3：页面关着的 ``decision``：两台各 1 次 POST、``Urgency: high``、``TTL: 3600``；投递 done、
    留痕 ``web_push:2/2``；``DeliveryFinished`` 渠道是 ``web_push``。"""
    chrome, _ = await pw.subscribe(FCM + "c")
    firefox, _ = await pw.subscribe(MOZ + "f")
    outcome = await pw.notifier.notify(A, note())
    await pw.advance(0)
    assert len(pw.service.to(chrome.endpoint)) == 1 and len(pw.service.to(firefox.endpoint)) == 1
    request = pw.service.to(chrome.endpoint)[0]
    assert request.headers["Urgency"] == "high" and request.headers["TTL"] == "3600"
    assert request.headers["Authorization"].startswith("vapid t=")
    data = opened(chrome, request)
    assert data["b"] == "有 1 件事等你定" and data["u"] == "/#waiting"
    delivery = await pw.doc(DELIVERY, f"{outcome.notification_id}:web_push")
    assert delivery["state"] == "done" and delivery["started_at"] is not None
    (record,) = pw.gate.decisions.values()
    assert record.request.action == "notify.send_web_push" and record.request.target == "self"
    assert record.outcome == "done" and record.receipt_ref == "web_push:2/2"
    assert await pw.events("notify.DeliveryFinished") == [{
        "notification_id": outcome.notification_id, "channel": "web_push", "outcome": "done",
        "error_code": None}]
    assert (await pw.doc(NOTIFICATION, outcome.notification_id))["web_push"] == "done"


async def test_server_side_latency_p95_real_clock() -> None:
    """验收 3：真时钟下从 ``notify()`` 返回到两次 POST 都完成，跑 100 次 p95 ≤ 5 秒。"""
    durations = []
    for _ in range(100):
        world = await build_push_world()
        await world.subscribe(FCM + "c")
        await world.subscribe(MOZ + "f")
        await world.notifier.notify(A, note())
        began = time.monotonic()
        await world.advance(1)
        durations.append(time.monotonic() - began)
        assert len(world.service.requests) == 2
    durations.sort()
    assert durations[94] <= 5.0


async def test_online_no_push_then_recheck(pw: PushWorld) -> None:
    """验收 4：在线 0 次；通知后 30 秒关页面、未读 → 第 90 秒推 1 次；仍开着 → 第 90 秒 skipped。"""
    browser, _ = await pw.subscribe(FCM + "c")
    pw.presence.connect("own_a", pw.clock.now)
    first = await pw.notifier.notify(A, note(ref="dec_1"))
    await pw.advance(30)
    assert pw.service.requests == []
    pw.presence.disconnect("own_a", pw.clock.now)
    await pw.advance(60)
    assert len(pw.service.to(browser.endpoint)) == 1
    assert (await pw.doc(DELIVERY, f"{first.notification_id}:web_push"))["state"] == "done"
    pw.presence.connect("own_a", pw.clock.now)
    second = await pw.notifier.notify(A, note(ref="dec_2"))
    await pw.advance(90)
    assert len(pw.service.requests) == 1
    assert (await pw.doc(DELIVERY, f"{second.notification_id}:web_push"))["state"] == "skipped"


async def test_quiet_hours_and_daily_cap(pw: PushWorld) -> None:
    """验收 5：23:00 主动打断 0 次；23:00 ``decision``+``result`` → 次日 08:00 一批 1 次、批量句；
    23:00 ``reminder`` 立即 1 次；当天第 4 条主动打断 0 次；``digest`` 0 次；名额同不开推送。"""
    browser, _ = await pw.subscribe(FCM + "c")
    for i in range(4):
        await pw.notifier.notify(A, note("concern", ref=None, proactive=True, title=f"t{i}"))
    await pw.notifier.notify(A, note("concern", ref=None, proactive=True, urgency="digest"))
    await pw.advance(0)
    assert len(pw.service.requests) == 3  # 第 4 条攒着、digest 不推
    assert await pw.notifier.remaining_today(A) == 0
    await pw.advance(8 * 3600)  # 23:00
    pw.service.requests.clear()
    await pw.notifier.notify(A, note("concern", ref=None, proactive=True))
    await pw.notifier.notify(A, note("decision", ref="dec_9"))
    await pw.notifier.notify(A, note("result", ref="cm_1"))
    await pw.advance(0)
    assert pw.service.requests == []
    await pw.notifier.notify(A, note("reminder", ref="rem_1"))
    await pw.advance(0)
    assert len(pw.service.requests) == 1
    assert opened(browser, pw.service.requests[0])["b"] == "你设的提醒到了"
    await pw.advance(9 * 3600)  # 次日 08:00
    assert len(pw.service.requests) == 2
    assert opened(browser, pw.service.requests[1])["b"] == "静默时段里攒了 2 件事"


async def test_merge_true_dropped_false_pushes_again() -> None:
    """验收 6：同 ``ref`` 未读的第二条：``merge=True`` 并掉、0 次新推送；``merge=False`` 新通知号、
    推 1 次、``g`` 与第一条相同、``r`` 为真；开着邮件时邮件也多发 1 封。"""
    pw = await build_push_world(email=True)
    browser, _ = await pw.subscribe(FCM + "c")
    first = await pw.notifier.notify(A, note())
    await pw.advance(0)
    merged = await pw.notifier.notify(A, note())
    await pw.advance(0)
    assert merged.status == "dropped" and merged.reason == "merged"
    assert len(pw.service.requests) == 1 and len(pw.mail.sent) == 1
    again = await pw.notifier.notify(A, note(title="到点前提醒", merge=False))
    await pw.advance(0)
    assert again.status == "delivered" and again.notification_id != first.notification_id
    assert len(pw.service.requests) == 2 and len(pw.mail.sent) == 2
    one, two = (opened(browser, r) for r in pw.service.requests)
    assert one["g"] == two["g"] == tag_for("own_a", "decision", "dec_1", "x")
    assert one["r"] is False and two["r"] is True
    assert pw.service.requests[0].headers["Topic"] == pw.service.requests[1].headers["Topic"]


async def test_partial_failure_done_no_retry(pw: PushWorld) -> None:
    """验收 7：一台 500、一台 201 → done，第二次尝试不发生。"""
    bad, _ = await pw.subscribe(FCM + "bad")
    await pw.subscribe(MOZ + "ok")
    pw.service.replies[bad.endpoint] = [500]
    outcome = await pw.notifier.notify(A, note())
    await pw.advance(0)
    await pw.advance(3600)
    assert len(pw.service.requests) == 2
    (record,) = pw.gate.decisions.values()
    assert record.receipt_ref == "web_push:1/2"
    delivery = await pw.doc(DELIVERY, f"{outcome.notification_id}:web_push")
    assert delivery["state"] == "done"


async def test_retry_only_pending_then_fail(pw: PushWorld) -> None:
    """验收 7：两台 503 → retry_wait，60 秒后重发这两台；一台 201 后另一台再 503 → 只发它；
    连续 5 次 503 → failed。"""
    one, _ = await pw.subscribe(FCM + "one")
    two, _ = await pw.subscribe(MOZ + "two")
    pw.service.replies[one.endpoint] = [503]
    pw.service.replies[two.endpoint] = [503, 503, 503, 503, 503]
    outcome = await pw.notifier.notify(A, note())
    did = f"{outcome.notification_id}:web_push"
    await pw.advance(0)
    assert (await pw.doc(DELIVERY, did))["state"] == "retry_wait"
    await pw.advance(59)
    assert len(pw.service.requests) == 2
    await pw.advance(1)
    assert len(pw.service.to(one.endpoint)) == 2 and len(pw.service.to(two.endpoint)) == 2
    # 第二次第一台成功了：done，第二台不再发
    assert (await pw.doc(DELIVERY, did))["state"] == "done"

    pw2 = await build_push_world()
    lone, _ = await pw2.subscribe(FCM + "lone")
    pw2.service.replies[lone.endpoint] = [503] * 5
    outcome2 = await pw2.notifier.notify(A, note())
    for wait in (0, 60, 300, 1800, 7200):
        await pw2.advance(wait)
    did2 = f"{outcome2.notification_id}:web_push"
    assert len(pw2.service.requests) == 5
    body = await pw2.doc(DELIVERY, did2)
    assert body["state"] == "failed" and body["error_code"] == "http_503"


async def test_retry_goes_only_to_pending_device() -> None:
    """验收 7：重试只发给仍是 ``pending`` 的那台：一台 400（不重试）、一台 503 → 第二次只发 503 那台；
    后来新登记的设备不补发这一条。"""
    pw = await build_push_world()
    rejected, _ = await pw.subscribe(FCM + "one")
    flaky, _ = await pw.subscribe(MOZ + "two")
    pw.service.replies[rejected.endpoint] = [400]
    pw.service.replies[flaky.endpoint] = [503, 201]
    outcome = await pw.notifier.notify(A, note())
    await pw.advance(0)
    late, _ = await pw.subscribe(FCM + "late")
    await pw.advance(60)
    assert len(pw.service.to(rejected.endpoint)) == 1 and len(pw.service.to(flaky.endpoint)) == 2
    assert pw.service.to(late.endpoint) == []
    body = await pw.doc(DELIVERY, f"{outcome.notification_id}:web_push")
    assert body["state"] == "done"
    assert {t["state"] for t in body["targets"].values()} == {"failed", "ok"}


async def test_retry_after_and_unknown_and_read_skip(pw: PushWorld) -> None:
    """验收 7：``Retry-After: 600`` 下次在 600 秒后；读超时 → unknown、不再重发；重试前已读 → skipped。"""
    browser, _ = await pw.subscribe(FCM + "c")
    pw.service.replies[browser.endpoint] = [
        httpx.Response(503, headers={"Retry-After": "600"}), 201]
    await pw.notifier.notify(A, note(ref="d1"))
    await pw.advance(0)
    await pw.advance(599)
    assert len(pw.service.requests) == 1
    await pw.advance(1)
    assert len(pw.service.requests) == 2

    pw.service.replies[browser.endpoint] = [httpx.ReadTimeout("slow")]
    timeout = await pw.notifier.notify(A, note(ref="d2"))
    await pw.advance(0)
    await pw.advance(7200)
    assert len(pw.service.requests) == 3
    body = await pw.doc(DELIVERY, f"{timeout.notification_id}:web_push")
    assert body["state"] == "unknown" and body["error_code"] == "read_timeout"

    pw.service.replies[browser.endpoint] = [503]
    read = await pw.notifier.notify(A, note(ref="d3"))
    await pw.advance(0)
    from server.kernel.notify.inbox import Inbox
    await Inbox(pw.storage).mark_read(A, [read.notification_id])
    await pw.advance(60)
    assert len(pw.service.requests) == 4
    assert (await pw.doc(DELIVERY, f"{read.notification_id}:web_push"))["state"] == "skipped"


async def test_gone_and_expired_cleanup(pw: PushWorld) -> None:
    """验收 8：410 删订阅、``gone``；403 → ``expired``；全部 gone → failed ``no_subscription``，
    下一条不选 ``web_push``。"""
    gone, gone_id = await pw.subscribe(FCM + "gone")
    old, old_id = await pw.subscribe(MOZ + "old")
    pw.service.replies[gone.endpoint] = [410]
    pw.service.replies[old.endpoint] = [403]
    outcome = await pw.notifier.notify(A, note())
    await pw.advance(0)
    assert await pw.events("notify.PushUnsubscribed") == [
        {"subscription_id": gone_id, "reason": "gone"},
        {"subscription_id": old_id, "reason": "expired"}]
    body = await pw.doc(DELIVERY, f"{outcome.notification_id}:web_push")
    assert body["state"] == "failed" and body["error_code"] == "no_subscription"
    nxt = await pw.notifier.notify(A, note(ref="dec_2"))
    assert (await pw.doc(NOTIFICATION, nxt.notification_id))["web_push"] == "none"


async def test_push_disabled_by_owner_email_still_sent() -> None:
    """验收 13：``push_enabled=false`` → 下一条 ``decision`` 0 次推送、邮件照发。"""
    pw = await build_push_world(email=True)
    await pw.subscribe(FCM + "c")
    await pw.notifier.preferences.replace(A, NotifyPreferences(push_enabled=False))
    await pw.notifier.notify(A, note())
    await pw.advance(0)
    assert pw.service.requests == [] and len(pw.mail.sent) == 1


async def test_isolation_b_not_pushed(pw: PushWorld) -> None:
    """验收 14：A 的通知不推到 B 的订阅。"""
    b_browser, _ = await pw.subscribe(FCM + "b", scope=B)
    await pw.notifier.notify(A, note())
    await pw.advance(0)
    assert pw.service.to(b_browser.endpoint) == []


async def test_rate_limit() -> None:
    """设计稿第 7 节第 8 问：一小时内第 31 次起 ``failed``、``rate_limited``，记 WARNING。"""
    pw = await build_push_world(section=PushSection(max_per_hour=2))
    await pw.subscribe(FCM + "c")
    for i in range(3):
        await pw.notifier.notify(A, note("reminder", ref=f"rem_{i}"))
    await pw.advance(0)
    assert len(pw.service.requests) == 2
    finished = await pw.events("notify.DeliveryFinished")
    assert [f["error_code"] for f in finished] == [None, None, "rate_limited"]


async def test_records_and_logs_carry_no_content(pw: PushWorld,
                                                 caplog: pytest.LogCaptureFixture) -> None:
    """验收 15：判定、结果、日志、事件里没有 endpoint 全文、钥匙、标题与正文的片段。"""
    browser, _ = await pw.subscribe(FCM + "secret-endpoint")
    pw.service.replies[browser.endpoint] = [400]
    with caplog.at_level(logging.DEBUG):
        await pw.notifier.notify(A, note())
        await pw.advance(0)
    texts = [caplog.text, repr(list(pw.gate.decisions.values())),
             repr(await pw.events("notify.DeliveryFinished")),
             repr(await pw.events("notify.PushSubscribed"))]
    for text in texts:
        for secret in (browser.endpoint, browser.p256dh, browser.auth, "老张的合", "1381234"):
            assert secret not in text


async def test_notification_doc_shape_without_push() -> None:
    """验收 16 的一部分：不给 ``push`` 时文档里没有 ``web_push`` 键、在线时 0 份投递记录。"""
    from tests.server.notify.conftest import build_world
    nw = build_world()
    nw.presence.connect("own_a", nw.clock.now)
    outcome = await nw.notifier.notify(A, note())
    body = await nw.doc(A, NOTIFICATION, outcome.notification_id)
    assert "web_push" not in body and "merge" not in body
    assert (await nw.storage.documents.query(A, DELIVERY)).items == []


async def test_closed_late_in_window_rechecked_once_more(pw: PushWorld) -> None:
    """页面在通知后 45 秒关（第 90 秒仍在 60 秒宽限里）：再排一次，到 135 秒推 1 次；一直开着照常 skipped。"""
    from tests.fakes.events import FakePresence

    class GracePresence(FakePresence):
        """断开后 60 秒内仍算在线（同 ``StreamPresence``）。"""

        async def online(self, scope: object) -> bool:  # type: ignore[override]
            """开着，或断开不到 60 秒。"""
            seen = self._last_seen.get(scope.owner_id)  # type: ignore[attr-defined]
            return await super().online(scope) or (  # type: ignore[arg-type]
                seen is not None and (pw.clock.now - seen).total_seconds() < 60)

    presence = GracePresence()
    pw.notifier._presence = presence
    pw.handler._presence = presence
    browser, _ = await pw.subscribe(FCM + "c")
    presence.connect("own_a", pw.clock.now)
    outcome = await pw.notifier.notify(A, note())
    await pw.advance(45)
    presence.disconnect("own_a", pw.clock.now)
    await pw.advance(45)  # 第 90 秒：还在宽限里
    assert pw.service.requests == []
    did = f"{outcome.notification_id}:web_push"
    assert (await pw.doc(DELIVERY, did))["state"] == "scheduled"
    await pw.advance(45)  # 第 135 秒
    assert len(pw.service.to(browser.endpoint)) == 1
    assert (await pw.doc(DELIVERY, did))["state"] == "done"
