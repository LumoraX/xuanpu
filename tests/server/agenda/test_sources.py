"""来源网关：写正本的失败归类、合并读时某家读不到、按外部 id 找条目。"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import anyio
import pytest

from server.contexts.agenda.application.sources import SourceGateway, WriteFailure
from server.kernel.connectors.sources import (
    EventDraft,
    OutwardNotAllowed,
    ReauthRequired,
    SourceWriteFailed,
    TodoDraft,
)
from server.kernel.errors import NotFoundError
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar, FakeSourceDirectory, FakeTodos

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from server.kernel.connectors.sources import ExternalEvent, ExternalTodo, SourceKind
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)


class SlowCalendar(FakeCalendar):
    """每次调用都先睡一秒的假日历：用来试超时。"""

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """睡一秒再读。"""
        await anyio.sleep(1)
        return await super().list_events(scope, start=start, end=end)

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """睡一秒再建。"""
        await anyio.sleep(1)
        return await super().create_event(scope, draft)


class ListingDirectory(FakeSourceDirectory):
    """多列出一家取不到的日历：来源目录说连着，``get`` 却取不到。"""

    async def sources(self, scope: Scope, kind: SourceKind) -> list[str]:
        """日历多一家 ``gone.calendar``。"""
        found = await super().sources(scope, kind)
        return [*found, "gone.calendar"] if kind == "calendar" else found


def _gateway(directory: FakeSourceDirectory, *, write_timeout: float = 10.0,
             read_timeout: float = 3.0) -> SourceGateway:
    """造一个网关。"""
    return SourceGateway(directory, write_timeout=write_timeout, read_timeout=read_timeout)


async def test_write_returns_value_and_primary() -> None:
    """写得进去时原样返回来源的结果；``primary`` 照来源目录。"""
    directory = FakeSourceDirectory()
    todos = FakeTodos()
    directory.connect("own_a", "todo", todos, primary=True)
    gateway = _gateway(directory)
    assert await gateway.primary(A, "todo") == "fake.todo"
    assert await gateway.primary(A, "calendar") is None
    assert await gateway.primary(B, "todo") is None
    made = await gateway.write("fake.todo",
                               lambda: gateway.todos("fake.todo").create_todo(A, TodoDraft("买菜")))
    assert not isinstance(made, WriteFailure)
    assert made.title == "买菜" and made.source_id == "fake.todo"


async def test_write_maps_failures() -> None:
    """可重试的写失败、要重新授权、超时、来源没接上，各归成一种 ``WriteFailure``。"""
    directory = FakeSourceDirectory()
    todos = FakeTodos()
    slow = SlowCalendar(source_id="slow.calendar")
    directory.connect("own_a", "todo", todos, primary=True)
    directory.connect("own_a", "calendar", slow, primary=True)
    gateway = _gateway(directory, write_timeout=0.05)

    def create() -> Awaitable[ExternalTodo]:
        """在待办来源建一条。"""
        return gateway.todos("fake.todo").create_todo(A, TodoDraft("x"))

    todos.fail_next(SourceWriteFailed(True))
    assert await gateway.write("fake.todo", create) == WriteFailure(
        "source_write_failed", "fake.todo")
    todos.fail_next(ReauthRequired("c1"))
    assert await gateway.write("fake.todo", create) == WriteFailure(
        "reauth_required", "fake.todo")
    draft = EventDraft("会", T0, T0 + timedelta(hours=1))
    assert await gateway.write(
        "slow.calendar", lambda: gateway.calendar("slow.calendar").create_event(A, draft),
    ) == WriteFailure("timeout", "slow.calendar")
    assert await gateway.write(
        "gone.todo", lambda: gateway.todos("gone.todo").create_todo(A, TodoDraft("x")),
    ) == WriteFailure("not_connected", "gone.todo")


async def test_outward_not_allowed_propagates() -> None:
    """``OutwardNotAllowed`` 不算写不进去：原样往外抛；别的异常也照常抛。"""
    directory = FakeSourceDirectory()
    calendar = FakeCalendar()
    directory.connect("own_a", "calendar", calendar, primary=True)
    gateway = _gateway(directory)
    draft = EventDraft("约老张", T0, T0 + timedelta(hours=1), attendees=("lao.zhang@x.com",))
    with pytest.raises(OutwardNotAllowed):
        await gateway.write("fake.calendar",
                            lambda: gateway.calendar("fake.calendar").create_event(A, draft))
    calendar.fail_next(RuntimeError("坏了"))
    with pytest.raises(RuntimeError):
        await gateway.write("fake.calendar", lambda: gateway.calendar("fake.calendar")
                            .create_event(A, EventDraft("会", T0, T0 + timedelta(hours=1))))


async def test_read_events_reports_unavailable_source(caplog: pytest.LogCaptureFixture) -> None:
    """两家日历一家要重新授权：返回另一家的日程，不可用名单写明那一家，并记 warning。"""
    directory = FakeSourceDirectory()
    google = FakeCalendar(source_id="google.calendar")
    feishu = FakeCalendar(source_id="feishu.calendar")
    directory.connect("own_a", "calendar", google, primary=True)
    directory.connect("own_a", "calendar", feishu)
    kept = google.seed(A, title="晨会", start=T0, end=T0 + timedelta(hours=1))
    feishu.seed(A, title="飞书的会", start=T0, end=T0 + timedelta(hours=1))
    feishu.fail_next(ReauthRequired("c"))
    gateway = _gateway(directory)
    with caplog.at_level(logging.WARNING):
        events, unavailable = await gateway.read_events(A, T0 - timedelta(days=1),
                                                        T0 + timedelta(days=1))
    assert events == [kept] and events[0].label == EXTERNAL_LABEL
    assert unavailable == ("feishu.calendar",)
    assert any("feishu.calendar" in record.getMessage() for record in caplog.records)
    # 下一次读得到了，两家都在
    events, unavailable = await gateway.read_events(A, T0 - timedelta(days=1),
                                                    T0 + timedelta(days=1))
    assert {e.source_id for e in events} == {"google.calendar", "feishu.calendar"}
    assert unavailable == ()
    # 别的主人什么都读不到，也没有不可用的来源
    assert await gateway.read_events(B, T0, T0 + timedelta(days=1)) == ([], ())


async def test_read_timeout_and_missing_source_are_unavailable() -> None:
    """读超时、来源目录里取不到的来源，都记进不可用名单（按来源顺序、不重复）。"""
    directory = ListingDirectory()
    slow = SlowCalendar(source_id="slow.calendar")
    fine = FakeCalendar(source_id="fine.calendar")
    directory.connect("own_a", "calendar", slow)
    directory.connect("own_a", "calendar", fine)
    fine.seed(A, title="会", start=T0, end=T0 + timedelta(hours=1))
    gateway = _gateway(directory, read_timeout=0.05)
    events, unavailable = await gateway.read_events(A, T0, T0 + timedelta(days=1))
    assert [e.title for e in events] == ["会"]
    assert unavailable == ("slow.calendar", "gone.calendar")


async def test_read_todos_include_done_and_unavailable() -> None:
    """待办：``include_done`` 照传给来源；一家读不到时其余照常。"""
    directory = FakeSourceDirectory()
    mine = FakeTodos(source_id="feishu.todo")
    broken = FakeTodos(source_id="google.todo")
    directory.connect("own_a", "todo", mine, primary=True)
    directory.connect("own_a", "todo", broken)
    open_one = mine.seed(A, title="写周报")
    done_one = mine.seed(A, title="交房租", done=True)
    gateway = _gateway(directory)
    broken.fail_next(SourceWriteFailed(True))
    todos, unavailable = await gateway.read_todos(A, include_done=False)
    assert todos == [open_one] and unavailable == ("google.todo",)
    todos, unavailable = await gateway.read_todos(A, include_done=True)
    assert todos == [open_one, done_one] and unavailable == ()


async def test_find_event_and_todo() -> None:
    """按外部 id 找得到日程与待办；不存在抛 ``NotFoundError``。"""
    directory = FakeSourceDirectory()
    calendar = FakeCalendar()
    todos = FakeTodos()
    directory.connect("own_a", "calendar", calendar)
    directory.connect("own_a", "todo", todos)
    far = calendar.seed(A, title="年会", start=T0 + timedelta(days=300),
                        end=T0 + timedelta(days=300, hours=2))
    done: ExternalTodo = todos.seed(A, title="报销", done=True)
    gateway = _gateway(directory)
    assert await gateway.find_event(A, "fake.calendar", far.external_id, now=T0) == far
    assert await gateway.find_todo(A, "fake.todo", done.external_id) == done
    with pytest.raises(NotFoundError):
        await gateway.find_event(A, "fake.calendar", "nope", now=T0)
    with pytest.raises(NotFoundError):
        await gateway.find_event(B, "fake.calendar", far.external_id, now=T0)
    with pytest.raises(NotFoundError):
        await gateway.find_todo(A, "fake.todo", "nope")
    with pytest.raises(NotFoundError):
        await gateway.find_todo(A, "gone.todo", done.external_id)


async def test_missing_external_item_is_not_found_not_disconnected() -> None:
    """来源还连着、只是那一条没了：``NotFoundError`` 原样往外抛，不说成「没连上」。"""
    directory = FakeSourceDirectory()
    todos = FakeTodos()
    directory.connect("own_a", "todo", todos, primary=True)
    gateway = _gateway(directory)
    with pytest.raises(NotFoundError):
        await gateway.write("fake.todo",
                            lambda: gateway.todos("fake.todo").complete_todo(A, "fake.todo-404"))
