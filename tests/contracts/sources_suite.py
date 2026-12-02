"""外部来源端口的契约套件（规范第 7.4 节）：假实现与 L5 的真实现（Google、飞书）都要过同一套。

用法：继承对应的 ``XxxContract``，只实现 ``make_*`` 钩子，返回一个 harness（包着来源本身，
再给出 ``seed`` 与计数这类测试专用的口子）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

import inspect
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Protocol

import pytest

from server.kernel.connectors.sources import (
    EventDraft,
    EventPatch,
    OutwardNotAllowed,
    SourceWriteFailed,
    TodoDraft,
)
from server.kernel.errors import NotFoundError
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.connectors.sources import (
        CalendarSource,
        Contact,
        ContactSource,
        DocReader,
        ExternalEvent,
        ExternalTodo,
        MailReader,
        MessageReader,
        SelfMessenger,
        TodoSource,
    )
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)
HOUR = timedelta(hours=1)
OTHER = "wang@x.com"


class CalendarHarness(Protocol):
    """日历的测试口子。"""

    source: CalendarSource
    me: str
    """主人在对方那边的地址（A、B 各自的由 harness 处理）。"""

    async def seed(self, scope: Scope, *, title: str, start: datetime, end: datetime,
                   attendees: tuple[str, ...] = (),
                   organizer_is_owner: bool = True) -> ExternalEvent:
        """直接在对方那边放一条（可以有别人参与）。"""
        ...

    def write_calls(self) -> int:
        """到对方的写调用次数（成功落到对方那边的）。"""
        ...


class TodoHarness(Protocol):
    """待办的测试口子。"""

    source: TodoSource

    async def seed(self, scope: Scope, *, title: str,
                   assigned_to_owner_only: bool = True) -> ExternalTodo:
        """直接在对方那边放一条。"""
        ...

    def write_calls(self) -> int:
        """到对方的写调用次数。"""
        ...


class ContactHarness(Protocol):
    """通讯录的测试口子。"""

    source: ContactSource

    async def seed(self, scope: Scope, *, name: str, email: str) -> Contact:
        """直接在对方那边放一个人。"""
        ...


class ReaderHarness(Protocol):
    """邮件、文档读取器的测试口子。"""

    source: MailReader | DocReader

    async def seed(self, scope: Scope, *, title: str, body: str) -> str:
        """放一条，返回它的外部 id。"""
        ...


class MessageHarness(Protocol):
    """消息读取器的测试口子。"""

    source: MessageReader

    async def seed(self, scope: Scope, *, text: str, at: datetime) -> str:
        """放一条在 ``at`` 时间的消息，返回它的外部 id。"""
        ...


class SelfMessengerHarness(Protocol):
    """发给自己的测试口子。"""

    source: SelfMessenger

    def delivered(self) -> list[tuple[str, str]]:
        """已送达的（收件人，文本）；收件人是主人本人。"""
        ...


class CalendarContract:
    """日历契约：只改主人一个人的日程，读来的是外部内容，主人之间隔离。"""

    deleted_client_id_raises: bool = True
    """删除后再用同一 client_id 建是否抛 ``SourceWriteFailed``；行为未核实的来源子类写 ``False``。"""

    async def make_calendar(self) -> CalendarHarness:
        """造一个新的日历 harness。"""
        raise NotImplementedError

    async def test_create_with_other_attendee_is_outward_and_no_write(self) -> None:
        """参与人里有别人：抛 ``OutwardNotAllowed``，对方一次写都没有。"""
        h = await self.make_calendar()
        before = h.write_calls()
        draft = EventDraft("会", T0, T0 + HOUR, attendees=(h.me, OTHER))
        with pytest.raises(OutwardNotAllowed):
            await h.source.create_event(A, draft)
        assert h.write_calls() == before

    async def test_update_delete_shared_event_refused_unchanged(self) -> None:
        """别人参与的日程：改与删都被拒，读回来原样不动。"""
        h = await self.make_calendar()
        seeded = await h.seed(A, title="评审", start=T0, end=T0 + HOUR,
                              attendees=(h.me, OTHER), organizer_is_owner=False)
        before = h.write_calls()
        with pytest.raises(OutwardNotAllowed):
            await h.source.update_event(A, seeded.external_id, EventPatch(title="改了"))
        with pytest.raises(OutwardNotAllowed):
            await h.source.delete_event(A, seeded.external_id)
        assert h.write_calls() == before
        events = await h.source.list_events(A, start=T0 - HOUR, end=T0 + 3 * HOUR)
        assert [e.title for e in events] == ["评审"]

    async def test_owner_only_roundtrip(self) -> None:
        """主人一个人的日程：建、改时间、删；读回的标签、来源、时区都对。"""
        h = await self.make_calendar()
        created = await h.source.create_event(A, EventDraft("写周报", T0, T0 + HOUR,
                                                            attendees=(h.me,)))
        moved = await h.source.update_event(
            A, created.external_id, EventPatch(start=T0 + HOUR, end=T0 + 2 * HOUR))
        assert moved.start == T0 + HOUR
        events = await h.source.list_events(A, start=T0 - HOUR, end=T0 + 4 * HOUR)
        assert [e.external_id for e in events] == [created.external_id]
        got = events[0]
        assert got.label == EXTERNAL_LABEL
        assert got.source_id == h.source.source_id
        assert got.start.tzinfo is not None
        assert got.start == T0 + HOUR
        await h.source.delete_event(A, created.external_id)
        assert await h.source.list_events(A, start=T0 - HOUR, end=T0 + 4 * HOUR) == []

    async def test_get_event(self) -> None:
        """自己的取得到；不存在返回 None；别的主人的返回 None。"""
        h = await self.make_calendar()
        mine = await h.source.create_event(A, EventDraft("取一条", T0, T0 + HOUR,
                                                         attendees=(h.me,)))
        got = await h.source.get_event(A, mine.external_id)
        assert got is not None
        assert got.external_id == mine.external_id
        assert got.title == "取一条"
        assert got.label == EXTERNAL_LABEL
        assert await h.source.get_event(A, "no-such-event") is None
        assert await h.source.get_event(B, mine.external_id) is None

    async def test_create_same_client_id_returns_existing(self) -> None:
        """同一主人同一 client_id 建两次：交回同一条，列表里只有一条；换主人各是各的。"""
        h = await self.make_calendar()
        draft = EventDraft("幂等", T0, T0 + HOUR, client_id="cli-1")
        first = await h.source.create_event(A, draft)
        second = await h.source.create_event(A, draft)
        assert second.external_id == first.external_id
        events = await h.source.list_events(A, start=T0 - HOUR, end=T0 + 3 * HOUR)
        assert [e.external_id for e in events] == [first.external_id]
        # 各主人各是各的日历：Google 的自定义 id 只由 client_id 决定，两边可以相同，所以只比列表
        other = await h.source.create_event(B, draft)
        again = await h.source.list_events(A, start=T0 - HOUR, end=T0 + 3 * HOUR)
        assert [e.external_id for e in again] == [first.external_id]
        theirs = await h.source.list_events(B, start=T0 - HOUR, end=T0 + 3 * HOUR)
        assert [e.external_id for e in theirs] == [other.external_id]

    async def test_create_client_id_of_deleted_event_fails(self) -> None:
        """对应的日程被删后再用同一 client_id 建：不悄悄复活，抛不可重试的 SourceWriteFailed。"""
        if not self.deleted_client_id_raises:
            pytest.skip("这家来源删除后重复键的行为未核实")
        h = await self.make_calendar()
        draft = EventDraft("删了", T0, T0 + HOUR, attendees=(h.me,), client_id="cli-del")
        first = await h.source.create_event(A, draft)
        await h.source.delete_event(A, first.external_id)
        with pytest.raises(SourceWriteFailed) as exc:
            await h.source.create_event(A, draft)
        assert exc.value.retryable is False

    async def test_isolation(self) -> None:
        """B 列不到 A 的日程，B 按 id 改抛 ``NotFoundError``。"""
        h = await self.make_calendar()
        mine = await h.source.create_event(A, EventDraft("私事", T0, T0 + HOUR,
                                                         attendees=(h.me,)))
        assert await h.source.list_events(B, start=T0 - HOUR, end=T0 + 3 * HOUR) == []
        with pytest.raises(NotFoundError):
            await h.source.update_event(B, mine.external_id, EventPatch(title="偷改"))
        again = await h.source.list_events(A, start=T0 - HOUR, end=T0 + 3 * HOUR)
        assert [e.title for e in again] == ["私事"]


class TodoContract:
    """待办契约：只碰只派给主人的。"""

    supports_client_id: bool = True
    """来源是否按 client_id 去重；不支持的（如 Google Tasks）子类写 ``False``。"""

    async def make_todos(self) -> TodoHarness:
        """造一个新的待办 harness。"""
        raise NotImplementedError

    async def test_shared_todo_refused(self) -> None:
        """不只派给主人的待办：改、完成、删都被拒；新建派给别人的也被拒；对方没有写。"""
        h = await self.make_todos()
        seeded = await h.seed(A, title="团队待办", assigned_to_owner_only=False)
        before = h.write_calls()
        with pytest.raises(OutwardNotAllowed):
            await h.source.complete_todo(A, seeded.external_id)
        with pytest.raises(OutwardNotAllowed):
            await h.source.delete_todo(A, seeded.external_id)
        with pytest.raises(OutwardNotAllowed):
            await h.source.create_todo(A, TodoDraft("派给别人", assigned_to_owner_only=False))
        assert h.write_calls() == before
        todos = await h.source.list_todos(A)
        assert [t.title for t in todos] == ["团队待办"]
        assert not todos[0].done

    async def test_create_same_client_id_returns_existing(self) -> None:
        """同一主人同一 client_id 建两次：交回同一条，列表里只有一条。"""
        if not self.supports_client_id:
            pytest.skip("这家来源没有幂等创建接口，不按 client_id 去重")
        h = await self.make_todos()
        draft = TodoDraft("幂等待办", client_id="cli-1")
        first = await h.source.create_todo(A, draft)
        second = await h.source.create_todo(A, draft)
        assert second.external_id == first.external_id
        assert [t.external_id for t in await h.source.list_todos(A)] == [first.external_id]
        other = await h.source.create_todo(B, draft)
        assert [t.external_id for t in await h.source.list_todos(A)] == [first.external_id]
        assert [t.external_id for t in await h.source.list_todos(B)] == [other.external_id]

    async def test_create_complete_delete(self) -> None:
        """只派给主人的待办：建、完成、删；读回的标签、来源对。"""
        h = await self.make_todos()
        created = await h.source.create_todo(A, TodoDraft("交报告"))
        assert created.label == EXTERNAL_LABEL
        assert created.source_id == h.source.source_id
        done = await h.source.complete_todo(A, created.external_id)
        assert done.done
        assert await h.source.list_todos(A) == []
        assert [t.external_id for t in await h.source.list_todos(A, include_done=True)] == [
            created.external_id]
        await h.source.delete_todo(A, created.external_id)
        assert await h.source.list_todos(A, include_done=True) == []
        assert await h.source.list_todos(B, include_done=True) == []


class ContactContract:
    """通讯录契约（只读）。"""

    async def make_contacts(self) -> ContactHarness:
        """造一个新的通讯录 harness。"""
        raise NotImplementedError

    async def test_query_and_get(self) -> None:
        """按名字、邮箱查；按 id 取；取不到返回 None；B 看不到 A 的。"""
        h = await self.make_contacts()
        zhang = await h.seed(A, name="张三", email="zhang@x.com")
        await h.seed(A, name="李四", email="li@x.com")
        by_name = await h.source.list_contacts(A, query="张三")
        assert [c.external_id for c in by_name] == [zhang.external_id]
        by_email = await h.source.list_contacts(A, query="li@x.com")
        assert [c.name for c in by_email] == ["李四"]
        got = await h.source.get_contact(A, zhang.external_id)
        assert got is not None
        assert got.label == EXTERNAL_LABEL
        assert got.source_id == h.source.source_id
        assert "zhang@x.com" in got.emails
        assert await h.source.get_contact(A, "no-such-id") is None
        assert await h.source.get_contact(B, zhang.external_id) is None
        assert await h.source.list_contacts(B, query="张三") == []


class ReaderContract:
    """邮件、文档读取器契约（只读）：读来的是外部内容的摘要。"""

    async def make_reader(self) -> ReaderHarness:
        """造一个新的读取器 harness。"""
        raise NotImplementedError

    async def test_search_returns_external_observation(self) -> None:
        """搜得到；结果带外部标签、带时区的读取时间、长度合规的摘要；B 搜不到。"""
        h = await self.make_reader()
        external_id = await h.seed(A, title="季度复盘", body="本季度的目标与进展。" * 20)
        hits = await h.source.search(A, "季度复盘")
        assert external_id in [o.external_id for o in hits]
        hit = next(o for o in hits if o.external_id == external_id)
        assert hit.label == EXTERNAL_LABEL
        assert hit.source == h.source.source_id
        assert hit.fetched_at.tzinfo is not None
        assert 0 < len(hit.summary) <= 600
        assert await h.source.search(B, "季度复盘") == []

    async def test_get_summary_missing_raises_not_found(self) -> None:
        """取不存在的、或别的主人的：抛 ``NotFoundError``。"""
        h = await self.make_reader()
        external_id = await h.seed(A, title="只给 A", body="内容")
        got = await h.source.get_summary(A, external_id)
        assert got.external_id == external_id
        assert got.label == EXTERNAL_LABEL
        with pytest.raises(NotFoundError):
            await h.source.get_summary(A, "no-such-id")
        with pytest.raises(NotFoundError):
            await h.source.get_summary(B, external_id)


class MessageContract:
    """消息读取器契约（只读）。"""

    async def make_messages(self) -> MessageHarness:
        """造一个新的消息 harness。"""
        raise NotImplementedError

    async def test_list_recent_since_newest_first(self) -> None:
        """只给 ``since`` 之后的，最新的在前；读回的标签、读取时间对。"""
        h = await self.make_messages()
        await h.seed(A, text="很早以前", at=T0 - 5 * HOUR)
        first = await h.seed(A, text="第一条", at=T0 + HOUR)
        second = await h.seed(A, text="第二条", at=T0 + 2 * HOUR)
        got = await h.source.list_recent(A, since=T0)
        assert [o.external_id for o in got] == [second, first]
        assert all(o.label == EXTERNAL_LABEL and o.fetched_at.tzinfo is not None for o in got)
        assert await h.source.list_recent(B, since=T0) == []


class SelfMessengerContract:
    """发给自己契约：只能发给主人本人。"""

    async def make_messenger(self) -> SelfMessengerHarness:
        """造一个新的 harness。"""
        raise NotImplementedError

    async def test_send_to_self_only_owner(self) -> None:
        """端口签名里没有收件人；送达的收件人就是主人本人。"""
        h = await self.make_messenger()
        params = list(inspect.signature(h.source.send_to_self).parameters)
        assert params == ["scope", "text"]
        message_id = await h.source.send_to_self(A, "提醒：明早九点开会")
        assert message_id
        assert h.delivered() == [(A.owner_id, "提醒：明早九点开会")]
