"""外部来源端口的契约测试（规范第 7.4 节）：假日历、待办、通讯录、邮件、文档、消息、发给自己、搜索、目录。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.kernel.connectors.sources import (
    EventDraft,
    EventPatch,
    OutwardNotAllowed,
    ReauthRequired,
    SearchUnavailable,
    SourceNotConnected,
    TodoDraft,
    TodoPatch,
)
from server.kernel.errors import NotFoundError
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for
from tests.fakes.sources import (
    FakeCalendar,
    FakeContacts,
    FakeDocs,
    FakeMail,
    FakeMessages,
    FakeSelfMessenger,
    FakeSourceDirectory,
    FakeTodos,
    FakeWebSearch,
)

A = scope_for("own_a")
B = scope_for("own_b")
ME = "me@example.com"
T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)
HOUR = timedelta(hours=1)


async def test_fake_calendar_rejects_other_attendees() -> None:
    """新建与修改只许参与人是主人自己；别人参与的日程改不了、删不了。"""
    cal = FakeCalendar(owner_addresses={ME})
    with pytest.raises(OutwardNotAllowed):
        await cal.create_event(A, EventDraft("会", T0, T0 + HOUR, attendees=(ME, "zhang@x.com")))
    mine = await cal.create_event(A, EventDraft("写周报", T0, T0 + HOUR, attendees=(ME,)))
    assert mine.label == EXTERNAL_LABEL
    assert mine.source_id == cal.source_id
    with pytest.raises(OutwardNotAllowed):
        await cal.update_event(A, mine.external_id, EventPatch(attendees=(ME, "li@x.com")))
    moved = await cal.update_event(A, mine.external_id, EventPatch(start=T0 + HOUR,
                                                                   end=T0 + 2 * HOUR))
    assert moved.start == T0 + HOUR and moved.title == "写周报"
    shared = cal.seed(A, title="评审", start=T0, end=T0 + HOUR, attendees=(ME, "wang@x.com"),
                      organizer_is_owner=False)
    with pytest.raises(OutwardNotAllowed):
        await cal.update_event(A, shared.external_id, EventPatch(title="改名"))
    with pytest.raises(OutwardNotAllowed):
        await cal.delete_event(A, shared.external_id)
    await cal.delete_event(A, mine.external_id)
    assert [e.title for e in await cal.list_events(A, start=T0, end=T0 + 3 * HOUR)] == ["评审"]


async def test_fake_calendar_window_and_isolation() -> None:
    """按 [start, end) 交叠取、按开始时间排；别的主人看不到，按 id 也改不了。"""
    cal = FakeCalendar(owner_addresses={ME})
    late = await cal.create_event(A, EventDraft("晚", T0 + 2 * HOUR, T0 + 3 * HOUR))
    await cal.create_event(A, EventDraft("早", T0, T0 + HOUR, busy=False))
    titles = [e.title for e in await cal.list_events(A, start=T0, end=T0 + 3 * HOUR)]
    assert titles == ["早", "晚"]
    assert await cal.list_events(A, start=T0 + HOUR, end=T0 + 2 * HOUR) == []
    assert await cal.list_events(B, start=T0, end=T0 + 3 * HOUR) == []
    with pytest.raises(NotFoundError):
        await cal.update_event(B, late.external_id, EventPatch(title="x"))
    with pytest.raises(ValueError, match="结束"):
        await cal.create_event(A, EventDraft("反了", T0 + HOUR, T0))


async def test_fake_source_failure_injection() -> None:
    """注入的故障在下一次调用时抛出（模拟授权失效等）。"""
    cal = FakeCalendar(owner_addresses={ME})
    cal.fail_next(ReauthRequired("conn_1"))
    with pytest.raises(ReauthRequired):
        await cal.list_events(A, start=T0, end=T0 + HOUR)
    assert await cal.list_events(A, start=T0, end=T0 + HOUR) == []


async def test_fake_todos_only_owner_assigned() -> None:
    """只碰只派给主人的待办：新建、改、完成、删都一样。"""
    todos = FakeTodos()
    with pytest.raises(OutwardNotAllowed):
        await todos.create_todo(A, TodoDraft("一起做", assigned_to_owner_only=False))
    mine = await todos.create_todo(A, TodoDraft("交房租", due=T0))
    assert mine.label == EXTERNAL_LABEL
    with pytest.raises(OutwardNotAllowed):
        await todos.update_todo(A, mine.external_id, TodoPatch(assigned_to_owner_only=False))
    shared = todos.seed(A, title="团队的事", assigned_to_owner_only=False)
    for call in (todos.update_todo(A, shared.external_id, TodoPatch(title="x")),
                 todos.complete_todo(A, shared.external_id),
                 todos.delete_todo(A, shared.external_id)):
        with pytest.raises(OutwardNotAllowed):
            await call
    done = await todos.complete_todo(A, mine.external_id)
    assert done.done
    assert [t.title for t in await todos.list_todos(A)] == ["团队的事"]
    assert {t.title for t in await todos.list_todos(A, include_done=True)} == {"团队的事", "交房租"}
    assert await todos.list_todos(B, include_done=True) == []


async def test_fake_contacts_query() -> None:
    """按名字或邮箱查；取不到返回 None。"""
    contacts = FakeContacts()
    zhang = contacts.seed(A, name="张三", emails=("zhang@x.com",), org="某公司")
    contacts.seed(A, name="李四", emails=("li@x.com",))
    assert [c.name for c in await contacts.list_contacts(A, query="张")] == ["张三"]
    assert [c.name for c in await contacts.list_contacts(A, query="li@")] == ["李四"]
    assert len(await contacts.list_contacts(A, limit=1)) == 1
    assert await contacts.get_contact(A, zhang.external_id) == zhang
    assert await contacts.get_contact(B, zhang.external_id) is None
    assert zhang.label == EXTERNAL_LABEL


@pytest.mark.parametrize("reader_type", [FakeMail, FakeDocs])
async def test_fake_readers_return_external_observations(reader_type: type[FakeMail]) -> None:
    """邮件与文档：搜摘要，结果一律外部内容；取不到摘要抛 ``NotFoundError``。"""
    clock = FakeClock(T0)
    reader = reader_type(clock=clock)
    first = reader.seed(A, summary="合同的修改意见", ref="https://mail.example.com/1")
    reader.seed(A, summary="周末聚餐")
    hits = await reader.search(A, "合同")
    assert [h.external_id for h in hits] == [first.external_id]
    assert all(h.label == EXTERNAL_LABEL and h.fetched_at == T0 for h in hits)
    assert (await reader.get_summary(A, first.external_id)).summary == "合同的修改意见"
    assert await reader.search(B, "合同") == []
    with pytest.raises(NotFoundError):
        await reader.get_summary(B, first.external_id)


async def test_fake_messages_since() -> None:
    """消息按时间取 ``since`` 之后的，最新的在前。"""
    messages = FakeMessages(clock=FakeClock(T0))
    messages.seed(A, summary="早上好", at=T0 - HOUR)
    newer = messages.seed(A, summary="开会了", at=T0 + HOUR)
    assert [m.external_id for m in await messages.list_recent(A, since=T0)] == [newer.external_id]
    assert len(await messages.list_recent(A, since=T0 - 2 * HOUR, limit=1)) == 1


async def test_fake_self_messenger() -> None:
    """只发给主人自己，返回消息 id。"""
    messenger = FakeSelfMessenger()
    message_id = await messenger.send_to_self(A, "记得带伞")
    assert message_id
    assert messenger.sent == [("own_a", "记得带伞")]
    with pytest.raises(ValueError, match="空"):
        await messenger.send_to_self(A, "  ")


async def test_fake_web_search() -> None:
    """搜索结果是外部内容并记下用途；关着时抛 ``SearchUnavailable("off")``。"""
    search = FakeWebSearch({"天气": [("北京明天晴", "https://weather.example.com")]},
                           clock=FakeClock(T0))
    hits = await search.search(A, "天气", purpose=UsagePurpose.VERIFICATION)
    assert [(h.summary, h.ref, h.label) for h in hits] == [
        ("北京明天晴", "https://weather.example.com", EXTERNAL_LABEL)]
    assert search.queries == [("own_a", "天气", UsagePurpose.VERIFICATION)]
    await search.search(A, "天气", purpose=UsagePurpose.OWNER_TASK,
                        labels=[EXTERNAL_LABEL])
    assert search.labels == [None, (EXTERNAL_LABEL,)]
    assert await search.search(A, "没有的", purpose=UsagePurpose.OWNER_TASK) == []
    off = FakeWebSearch({}, unavailable="off", clock=FakeClock(T0))
    with pytest.raises(SearchUnavailable) as caught:
        await off.search(A, "x", purpose=UsagePurpose.OWNER_TASK)
    assert caught.value.reason == "off"


async def test_source_directory_primary_and_sources() -> None:
    """目录：按主人记连了哪些来源、哪家为准；没连时 primary 为 None。"""
    directory = FakeSourceDirectory()
    google = FakeCalendar(source_id="google.calendar", owner_addresses={ME})
    feishu = FakeCalendar(source_id="feishu.calendar", owner_addresses={ME})
    directory.connect("own_a", "calendar", google, primary=True)
    directory.connect("own_a", "calendar", feishu)
    assert await directory.primary(A, "calendar") == "google.calendar"
    assert await directory.sources(A, "calendar") == ["google.calendar", "feishu.calendar"]
    assert await directory.primary(A, "todo") is None
    assert await directory.primary(B, "calendar") is None
    assert await directory.sources(B, "calendar") == []
    assert directory.get("feishu.calendar") is feishu
    with pytest.raises(NotFoundError):
        directory.get("nope")
    with pytest.raises(SourceNotConnected) as caught:
        directory.require(B, "calendar")
    assert caught.value.kind == "calendar"
    with pytest.raises(ValueError, match="为准"):
        directory.connect("own_a", "mail", FakeMail(clock=FakeClock(T0)), primary=True)


def test_external_event_v2_fields_default_none() -> None:
    """第二版加的 ``my_response``、``organizer`` 追加在末尾、缺省为 ``None``（契约稿第 7 节）。"""
    from dataclasses import fields

    from server.kernel.connectors.sources import ExternalEvent

    event = ExternalEvent("s", "e", "会", T0, T0 + HOUR, False, (ME,), True)
    assert (event.my_response, event.organizer) == (None, None)
    assert [f.name for f in fields(ExternalEvent)][-2:] == ["my_response", "organizer"]
