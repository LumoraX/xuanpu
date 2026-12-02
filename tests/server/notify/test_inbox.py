"""收件箱测试：筛选、翻页、标已读只发一次事件。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from tests.server.notify.conftest import A, B
from tests.server.notify.test_notifier import note

if TYPE_CHECKING:
    from tests.server.notify.conftest import World


async def test_list_filters_and_pages(world: World) -> None:
    """按状态、未读、起始时间筛；limit=2 翻页，新的在前。"""
    ids = []
    for i in range(3):
        ids.append((await world.notifier.notify(A, note(title=f"t{i}"))).notification_id)
        await world.clock.advance(60)
    digest = await world.notifier.notify(A, note(urgency="digest"))
    first = await world.inbox.list_page(A, limit=2)
    assert [i["notification_id"] for i in first["items"]] == [digest.notification_id, ids[2]]
    rest = await world.inbox.list_page(A, limit=2, after=first["next_after"])
    assert [i["notification_id"] for i in rest["items"]] == [ids[1], ids[0]]
    deferred = await world.inbox.list_page(A, state="deferred")
    assert [i["notification_id"] for i in deferred["items"]] == [digest.notification_id]
    since = world.clock.now - timedelta(seconds=90)
    recent = await world.inbox.list_page(A, since=since)
    assert {i["notification_id"] for i in recent["items"]} == {digest.notification_id, ids[2]}
    await world.inbox.mark_read(A, [ids[0]])
    unread = await world.inbox.list_page(A, unread=True)
    assert ids[0] not in [i["notification_id"] for i in unread["items"]]


async def test_mark_read_emits_event_once(world: World) -> None:
    """重复标已读只发一次事件；全部已读只列确实变了的；别的主人的号没用。"""
    one = (await world.notifier.notify(A, note(title="a"))).notification_id
    two = (await world.notifier.notify(A, note(title="b"))).notification_id
    assert await world.inbox.mark_read(A, [one]) == [one]
    assert await world.inbox.mark_read(A, [one]) == []
    assert await world.inbox.mark_read(B, [two]) == []
    assert await world.inbox.mark_read(A, None) == [two]
    read = await world.events(A, "notify.NotificationRead")
    assert read == [{"notification_ids": [one]}, {"notification_ids": [two]}]
