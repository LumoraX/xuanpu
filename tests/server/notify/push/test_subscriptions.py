"""推送订阅的登记、上限、清理与隔离（N6 设计稿第 5.1、5.5 节，验收 8、9、14、15）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.kernel.config_sections.v2_push import PushSection
from server.kernel.notify.push.sender import SendResult
from server.kernel.notify.push.subscriptions import (
    COLLECTION,
    PushEndpointInvalid,
    SubscriptionStore,
    host_allowed,
    subscription_id,
)
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for
from tests.server.notify.push.browsers import Browser

A = scope_for("own_a")
B = scope_for("own_b")
START = datetime(2026, 12, 8, 7, tzinfo=UTC)
FCM = "https://fcm.googleapis.com/fcm/send/"


async def public_resolver(host: str, port: int) -> list[str]:
    """假解析：``evil`` 打头的解析到内网，其余是公网地址。"""
    if host.startswith("ten."):
        return ["10.0.0.5"]
    if host.startswith("meta."):
        return ["169.254.169.254"]
    return ["142.250.1.1", "2607:f8b0::1"]


def make(clock: FakeClock, *, hosts: tuple[str, ...] | None = None) -> tuple[
        SubscriptionStore, MemoryStorage]:
    """一套订阅存储。"""
    storage = MemoryStorage(clock=lambda: clock.now)
    store = SubscriptionStore(storage, hosts=hosts or PushSection().endpoint_hosts,
                              max_devices=10, now=lambda: clock.now, resolve=public_resolver)
    return store, storage


async def _events(storage: MemoryStorage, type: str) -> list[dict[str, object]]:
    """A 的某类事件载荷。"""
    return [e.payload for e in await storage.read(A, types={type})]


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/fcm/send/x",
    "https://fcm.googleapis.com:8443/fcm/send/x",
    "https://push.example.com/x",
    "https://ten.push.apple.com/x",
    "https://meta.push.apple.com/x",
])
async def test_bad_endpoints_rejected(endpoint: str) -> None:
    """非 https、非 443、不认得的主机、解析到内网或元数据地址：一律 400 ``push_endpoint_invalid``。"""
    store, _ = make(FakeClock(START))
    browser = Browser(endpoint)
    with pytest.raises(PushEndpointInvalid) as caught:
        await store.register(A, endpoint=endpoint, p256dh=browser.p256dh, auth=browser.auth,
                             ua_hint=None)
    assert caught.value.status == 400 and caught.value.code == "push_endpoint_invalid"


async def test_bad_keys_rejected() -> None:
    """``p256dh`` 64 字节、``auth`` 15 字节都不收。"""
    store, _ = make(FakeClock(START))
    browser = Browser(FCM + "k")
    short_point = Browser(FCM + "k").p256dh[:-2]
    with pytest.raises(PushEndpointInvalid):
        await store.register(A, endpoint=browser.endpoint, p256dh=short_point, auth=browser.auth,
                             ua_hint=None)
    with pytest.raises(PushEndpointInvalid):
        await store.register(A, endpoint=browser.endpoint, p256dh=browser.p256dh,
                             auth=browser.auth[:-2], ua_hint=None)
    with pytest.raises(PushEndpointInvalid):
        await store.register(A, endpoint=FCM + "x" * 1100, p256dh=browser.p256dh,
                             auth=browser.auth, ua_hint=None)


def test_host_patterns() -> None:
    """``*.`` 只认子域。"""
    hosts = PushSection().endpoint_hosts
    assert host_allowed("web.push.apple.com", hosts)
    assert host_allowed("api.push.apple.com", hosts)
    assert not host_allowed("push.apple.com", hosts)
    assert host_allowed("wns2-par02p.notify.windows.com", hosts)
    assert not host_allowed("fcm.googleapis.com.evil.io", hosts)


async def test_same_endpoint_same_id_one_event() -> None:
    """同一 endpoint 两次：同一个号，``PushSubscribed`` 只 1 条；事件里没有 endpoint 全文与钥匙。"""
    store, storage = make(FakeClock(START))
    browser = Browser(FCM + "same")
    first = await store.register(A, endpoint=browser.endpoint, p256dh=browser.p256dh,
                                 auth=browser.auth, ua_hint="Chrome\x07 on Mac" + "x" * 60)
    again = await store.register(A, endpoint=browser.endpoint, p256dh=browser.p256dh,
                                 auth=browser.auth, ua_hint=None)
    assert first.created and not again.created
    assert first.subscription_id == again.subscription_id == subscription_id(browser.endpoint)
    events = await _events(storage, "notify.PushSubscribed")
    assert len(events) == 1
    assert events[0]["endpoint_host"] == "fcm.googleapis.com"
    assert len(str(events[0]["ua_hint"])) == 40 and "\x07" not in str(events[0]["ua_hint"])
    text = repr(events)
    assert browser.endpoint not in text and browser.p256dh not in text and browser.auth not in text


async def test_eleventh_evicts_oldest() -> None:
    """第 11 台登记：最久没送达的那台被删，``reason="expired"``。"""
    clock = FakeClock(START)
    store, storage = make(clock)
    ids = []
    for i in range(10):
        b = Browser(f"{FCM}{i}")
        ids.append((await store.register(A, endpoint=b.endpoint, p256dh=b.p256dh, auth=b.auth,
                                          ua_hint=None)).subscription_id)
        await clock.advance(60)
    # 第 0 台最近送达过，第 1 台成了最旧的
    await store.apply(A, {ids[0]: SendResult("ok", 201, None, "")})
    b = Browser(f"{FCM}new")
    await store.register(A, endpoint=b.endpoint, p256dh=b.p256dh, auth=b.auth, ua_hint=None)
    left = {d.id for d in await store.list(A)}
    assert len(left) == 10 and ids[1] not in left and ids[0] in left
    assert await _events(storage, "notify.PushUnsubscribed") == [
        {"subscription_id": ids[1], "reason": "expired"}]


async def test_apply_results_and_stale_prune() -> None:
    """410 删、``gone``；403 删、``expired``；失败计数；连续 10 次且首败在 31 天前的被清理。"""
    clock = FakeClock(START)
    store, storage = make(clock)
    subs = []
    for name in ("g", "e", "f"):
        b = Browser(FCM + name)
        subs.append((await store.register(A, endpoint=b.endpoint, p256dh=b.p256dh, auth=b.auth,
                                           ua_hint=None)).subscription_id)
    gone, expired, flaky = subs
    await store.apply(A, {gone: SendResult("gone", 410, None, "http_410"),
                          expired: SendResult("expired", 403, None, "http_403"),
                          flaky: SendResult("pending", 503, None, "http_503")})
    assert await _events(storage, "notify.PushUnsubscribed") == [
        {"subscription_id": gone, "reason": "gone"},
        {"subscription_id": expired, "reason": "expired"}]
    doc = await storage.documents.get(A, COLLECTION, flaky)
    assert doc is not None and doc.body["fail_streak"] == 1
    for _ in range(9):
        await store.apply(A, {flaky: SendResult("pending", 503, None, "http_503")})
    assert await store.prune_stale(A) == 0  # 连续 10 次，但还不到 30 天
    await clock.advance(timedelta(days=31).total_seconds())
    assert await store.prune_stale(A) == 1
    assert await store.list(A) == []


async def test_ok_resets_streak() -> None:
    """任何一次 ``ok`` 清零。"""
    store, storage = make(FakeClock(START))
    b = Browser(FCM + "r")
    sid = (await store.register(A, endpoint=b.endpoint, p256dh=b.p256dh, auth=b.auth,
                                ua_hint=None)).subscription_id
    await store.apply(A, {sid: SendResult("pending", 500, None, "http_500")})
    await store.apply(A, {sid: SendResult("ok", 201, None, "")})
    doc = await storage.documents.get(A, COLLECTION, sid)
    assert doc is not None and doc.body["fail_streak"] == 0 and doc.body["first_fail_at"] is None


async def test_owner_isolation() -> None:
    """B 看不到、删不了 A 的订阅。"""
    store, _ = make(FakeClock(START))
    b = Browser(FCM + "iso")
    sid = (await store.register(A, endpoint=b.endpoint, p256dh=b.p256dh, auth=b.auth,
                                ua_hint=None)).subscription_id
    assert await store.list(B) == []
    assert await store.remove(B, sid, "owner") is False
    assert [d.id for d in await store.list(A)] == [sid]
