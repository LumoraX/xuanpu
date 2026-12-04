"""``OwnerNotifier`` 测试（L11 设计稿第 6 节验收 1、4–7、10、12 与审查重点 1、5）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import anyio

from server.kernel.notify.notifier import DELIVER_TOPIC, DELIVERY, NOTIFICATION
from server.kernel.notify.ports import Notification
from tests.server.notify.conftest import HOUR, A, B

if TYPE_CHECKING:
    from tests.server.notify.conftest import World


def note(kind: str = "concern", *, proactive: bool = True, ref: str | None = None,
         urgency: str = "interrupt", title: str = "标题") -> Notification:
    """造一条通知。"""
    return Notification(kind=kind, urgency=urgency, title=title, body="正文",  # type: ignore[arg-type]
                        ref=ref, proactive=proactive)


EXEMPT = (("reminder", "rem_1"), ("result", "cm_1"), ("follow_up", "cm_2"), ("decision", "dec_1"))


async def test_default_remaining_is_three(nw: World) -> None:
    """验收 1：新主人的设置是默认值，今天还剩 3 次。"""
    prefs = await nw.notifier.preferences.get(A)
    assert (prefs.brief_time, prefs.quiet_start, prefs.quiet_end, prefs.daily_limit,
            prefs.email_enabled, prefs.self_message_enabled) == (
        "08:00", "22:00", "08:00", 3, True, False)
    assert await nw.notifier.remaining_today(A) == 3


async def test_four_proactive_fourth_deferred(nw: World) -> None:
    """验收 4：连续 4 条主动的，前 3 条送达、第 4 条攒着；晨报不计。"""
    remaining = []
    statuses = []
    for _ in range(4):
        outcome = await nw.notifier.notify(A, note(title=f"t{len(statuses)}"))
        statuses.append((outcome.status, outcome.reason))
        remaining.append(await nw.notifier.remaining_today(A))
        await nw.clock.advance(1800)
    assert statuses == [("delivered", "")] * 3 + [("deferred", "daily_limit")]
    assert remaining == [2, 1, 0, 0]
    brief = await nw.notifier.notify(A, note("brief", urgency="digest"))
    assert brief.status == "delivered"
    assert await nw.notifier.remaining_today(A) == 0


async def test_exempt_ten_and_budget(nw: World) -> None:
    """验收 5：月上限超了，豁免的照送且不计数；主动的与晨报丢弃、理由 budget。"""
    nw.budget.current = "over_cap"
    for i in range(10):
        kind, ref = EXEMPT[i % 4]
        outcome = await nw.notifier.notify(A, note(kind, proactive=False, ref=f"{ref}_{i}"))
        assert outcome.status == "delivered", kind
    assert await nw.notifier.remaining_today(A) == 3
    concern = await nw.notifier.notify(A, note("concern"))
    assert (concern.status, concern.reason) == ("dropped", "budget")
    brief = await nw.notifier.notify(A, note("brief", urgency="digest"))
    assert (brief.status, brief.reason) == ("dropped", "budget")
    assert await nw.storage.documents.get(A, NOTIFICATION, concern.notification_id) is None


async def test_near_cap_still_delivers_proactive(nw: World) -> None:
    """快到上限只停主动工作本身，不拦管家「先说」的那条提醒。"""
    nw.budget.current = "near_cap"
    assert (await nw.notifier.notify(A, note("concern"))).status == "delivered"


async def test_quiet_proactive_deferred_listed_next_morning(nw: World) -> None:
    """验收 6：23:00 的主动打断攒着、不发邮件；次日 08:00 按 deferred 查得到。"""
    await nw.clock.advance(13 * HOUR)  # 上海 23:00
    outcome = await nw.notifier.notify(A, note("concern"))
    assert (outcome.status, outcome.reason) == ("deferred", "quiet_hours")
    assert await nw.scheduler.pending(A) == []
    await nw.clock.advance(9 * HOUR)  # 次日 08:00
    listed = await nw.inbox.list_page(A, state="deferred")
    assert [i["notification_id"] for i in listed["items"]] == [outcome.notification_id]


async def test_quiet_reminder_mail_now_decision_mail_at_eight(nw: World) -> None:
    """验收 6：离线时 23:00 的提醒当时排邮件；决定页面内送达、邮件排到 08:00 合并发。"""
    await nw.clock.advance(13 * HOUR)
    reminder = await nw.notifier.notify(A, note("reminder", proactive=False, ref="rem_1"))
    decision = await nw.notifier.notify(A, note("decision", proactive=False, ref="dec_1"))
    assert reminder.status == decision.status == "delivered"
    timers = {t.key: t for t in await nw.scheduler.pending(A, topic=DELIVER_TOPIC)}
    now_key = f"notify.deliver:{reminder.notification_id}:email"
    assert timers[now_key].at == nw.clock.now
    batch = timers["notify.deliver:quiet-202612020800:email"]
    assert batch.at == datetime(2026, 12, 2, 0, tzinfo=UTC)
    assert batch.payload == {"delivery_id": "quiet-202612020800:email", "batch": True}
    body = await nw.doc(A, NOTIFICATION, decision.notification_id)
    assert body["email"] == "quiet"


async def test_merge_same_kind_ref(nw: World) -> None:
    """验收 7：同一 (kind, ref) 未读时再来一条，并进去、不占次数。"""
    first = await nw.notifier.notify(A, note("concern", ref="m_1"))
    second = await nw.notifier.notify(A, note("concern", ref="m_1", title="新的"))
    assert (second.status, second.reason) == ("dropped", "merged")
    assert second.notification_id == first.notification_id
    body = await nw.doc(A, NOTIFICATION, first.notification_id)
    assert (body["merged_count"], body["title"]) == (2, "新的")
    assert await nw.notifier.remaining_today(A) == 2
    merged = await nw.events(A, "notify.NotificationMerged")
    assert [m["merged_count"] for m in merged] == [2]


async def test_merge_stops_after_read(nw: World) -> None:
    """读过之后再来同类的，是一条新通知。"""
    first = await nw.notifier.notify(A, note("result", proactive=False, ref="cm_1"))
    await nw.inbox.mark_read(A, [first.notification_id])
    again = await nw.notifier.notify(A, note("result", proactive=False, ref="cm_1"))
    assert again.status == "delivered" and again.notification_id != first.notification_id


async def test_no_merge_without_ref(nw: World) -> None:
    """审查重点 1：不带 ref 的两条不合并。"""
    first = await nw.notifier.notify(A, note("concern"))
    second = await nw.notifier.notify(A, note("concern"))
    assert first.status == second.status == "delivered"
    assert first.notification_id != second.notification_id


async def test_kind_mismatch_counts(nw: World) -> None:
    """验收 10：concern 说自己不主动、提醒没带 ref，都按主动算。"""
    await nw.notifier.notify(A, note("concern", proactive=False))
    await nw.notifier.notify(A, note("reminder", proactive=False))
    assert await nw.notifier.remaining_today(A) == 1
    await nw.clock.advance(13 * HOUR)
    late = await nw.notifier.notify(A, note("concern", proactive=False))
    assert (late.status, late.reason) == ("deferred", "quiet_hours")


async def test_online_no_timer(nw: World) -> None:
    """页面开着：只进通知块，不排邮件。"""
    nw.presence.connect("own_a", nw.clock.now)
    await nw.notifier.notify(A, note("concern"))
    assert await nw.scheduler.pending(A) == []


async def test_offline_schedules_email(nw: World) -> None:
    """页面关着：排一个立即到点的邮件投递，并写下投递记录。"""
    outcome = await nw.notifier.notify(A, note("concern"))
    key = f"notify.deliver:{outcome.notification_id}:email"
    assert [t.key for t in await nw.scheduler.pending(A)] == [key]
    delivery = await nw.doc(A, "notify.delivery", f"{outcome.notification_id}:email")
    assert (delivery["state"], delivery["notification_ids"]) == (
        "scheduled", [outcome.notification_id])


async def test_no_email_address_no_timer(nw: World) -> None:
    """主人没邮箱：照常送达页面内，不排邮件、不抛错。"""
    nw.profiles.set("own_a", email=None)
    assert (await nw.notifier.notify(A, note("concern"))).status == "delivered"
    assert await nw.scheduler.pending(A) == []
    assert await nw.notifier.email_available(A) is False


async def test_events_posted_with_outcome(nw: World) -> None:
    """送达与推迟的都发 NotificationPosted，outcome 如实。"""
    await nw.notifier.notify(A, note("concern"))
    await nw.notifier.notify(A, note("concern", urgency="digest"))
    posted = await nw.events(A, "notify.NotificationPosted")
    assert [(p["outcome"], p["proactive"]) for p in posted] == [
        ("delivered", True), ("deferred", True)]


async def test_concurrent_notify_never_exceeds_limit(nw: World) -> None:
    """审查重点 5：并发 5 条主动的，恰好 3 条送达。"""
    results: list[str] = []

    async def one(i: int) -> None:
        results.append((await nw.notifier.notify(A, note(title=f"c{i}"))).status)

    async with anyio.create_task_group() as tg:
        for i in range(5):
            tg.start_soon(one, i)
    assert sorted(results) == ["deferred", "deferred", "delivered", "delivered", "delivered"]
    assert await nw.notifier.remaining_today(A) == 0


async def test_isolation(nw: World) -> None:
    """验收 12：B 看不到 A 的通知；A 的邮件定时排在 A 名下。"""
    outcome = await nw.notifier.notify(A, note("concern"))
    assert (await nw.inbox.list_page(B))["items"] == []
    assert await nw.storage.documents.get(B, NOTIFICATION, outcome.notification_id) is None
    assert await nw.scheduler.pending(B) == []
    assert len(await nw.scheduler.pending(A)) == 1


async def test_merge_false_new_notification_and_email(nw: World) -> None:
    """N6 第 5.6 节：同 ``(kind, ref)`` 未读时 ``merge=False`` 另起一条、照常排邮件、不发合并事件。"""
    first = await nw.notifier.notify(A, note("decision", proactive=False, ref="dec_1"))
    second = await nw.notifier.notify(A, Notification(
        kind="decision", urgency="interrupt", title="到点前提醒", body="正文", ref="dec_1",
        proactive=False, merge=False))
    assert second.status == "delivered" and second.notification_id != first.notification_id
    assert await nw.events(A, "notify.NotificationMerged") == []
    body = await nw.doc(A, NOTIFICATION, second.notification_id)
    assert body["email"] == "scheduled" and body["merged_count"] == 1
    assert await nw.storage.documents.get(A, DELIVERY, f"{second.notification_id}:email")
    assert await nw.notifier.remaining_today(A) == 3
