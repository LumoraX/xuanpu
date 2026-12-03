"""用假实现跑外部来源的契约套件（真实现在 ``tests/plugins/connections`` 里各自再跑一遍）。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from tests.contracts.sources_suite import (
    CalendarContract,
    ContactContract,
    MessageContract,
    ReaderContract,
    SelfMessengerContract,
    TodoContract,
)
from tests.fakes.scheduler import FakeClock
from tests.fakes.sources import (
    FakeCalendar,
    FakeContacts,
    FakeDocs,
    FakeMail,
    FakeMessages,
    FakeSelfMessenger,
    FakeTodos,
)

if TYPE_CHECKING:
    from server.kernel.connectors.sources import (
        Contact,
        EventDraft,
        EventPatch,
        ExternalEvent,
        ExternalTodo,
        Observation,
        TodoDraft,
        TodoPatch,
    )
    from server.kernel.scope import Scope
    from tests.contracts.sources_suite import (
        CalendarHarness,
        ContactHarness,
        MessageHarness,
        ReaderHarness,
        SelfMessengerHarness,
        TodoHarness,
    )

ME = "me@example.com"


class _CountingCalendar:
    """包着假日历：成功落下的写调用记一次。"""

    def __init__(self, inner: FakeCalendar) -> None:
        """记下被包的假日历。"""
        self._inner = inner
        self.source_id = inner.source_id
        self.writes = 0

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """转给假日历。"""
        return await self._inner.list_events(scope, start=start, end=end)

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """转给假日历。"""
        return await self._inner.get_event(scope, external_id)

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """转给假日历，成功才计数。"""
        event = await self._inner.create_event(scope, draft)
        self.writes += 1
        return event

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """转给假日历，成功才计数。"""
        event = await self._inner.update_event(scope, external_id, patch)
        self.writes += 1
        return event

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """转给假日历，成功才计数。"""
        await self._inner.delete_event(scope, external_id)
        self.writes += 1


class _FakeCalendarHarness:
    """假日历的 harness：A、B 共用一个主人地址（假实现是全局的）。"""

    def __init__(self) -> None:
        """造假日历与计数包装。"""
        self._fake = FakeCalendar(owner_addresses={ME})
        self.source = _CountingCalendar(self._fake)
        self.me = ME

    async def seed(self, scope: Scope, *, title: str, start: datetime, end: datetime,
                   attendees: tuple[str, ...] = (),
                   organizer_is_owner: bool = True) -> ExternalEvent:
        """直接放进假日历，不计数。"""
        return self._fake.seed(scope, title=title, start=start, end=end, attendees=attendees,
                               organizer_is_owner=organizer_is_owner)

    def write_calls(self) -> int:
        """成功的写调用次数。"""
        return self.source.writes


class _CountingTodos:
    """包着假待办：成功落下的写调用记一次。"""

    def __init__(self, inner: FakeTodos) -> None:
        """记下被包的假待办。"""
        self._inner = inner
        self.source_id = inner.source_id
        self.writes = 0

    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]:
        """转给假待办。"""
        return await self._inner.list_todos(scope, include_done=include_done)

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """转给假待办，成功才计数。"""
        todo = await self._inner.create_todo(scope, draft)
        self.writes += 1
        return todo

    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo:
        """转给假待办，成功才计数。"""
        todo = await self._inner.update_todo(scope, external_id, patch)
        self.writes += 1
        return todo

    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo:
        """转给假待办，成功才计数。"""
        todo = await self._inner.complete_todo(scope, external_id)
        self.writes += 1
        return todo

    async def delete_todo(self, scope: Scope, external_id: str) -> None:
        """转给假待办，成功才计数。"""
        await self._inner.delete_todo(scope, external_id)
        self.writes += 1


class _FakeTodoHarness:
    """假待办的 harness。"""

    def __init__(self) -> None:
        """造假待办与计数包装。"""
        self._fake = FakeTodos()
        self.source = _CountingTodos(self._fake)

    async def seed(self, scope: Scope, *, title: str,
                   assigned_to_owner_only: bool = True) -> ExternalTodo:
        """直接放进假待办，不计数。"""
        return self._fake.seed(scope, title=title, assigned_to_owner_only=assigned_to_owner_only)

    def write_calls(self) -> int:
        """成功的写调用次数。"""
        return self.source.writes


class _FakeContactHarness:
    """假通讯录的 harness。"""

    def __init__(self) -> None:
        """造假通讯录。"""
        self.source = FakeContacts()

    async def seed(self, scope: Scope, *, name: str, email: str) -> Contact:
        """放进一个人。"""
        return self.source.seed(scope, name=name, emails=(email,))


class _FakeReaderHarness:
    """假读取器（邮件、文档）的 harness。"""

    def __init__(self, source: FakeMail | FakeDocs) -> None:
        """记下被测的假读取器。"""
        self.source: FakeMail | FakeDocs = source

    async def seed(self, scope: Scope, *, title: str, body: str) -> str:
        """放一条，摘要是标题加正文。"""
        observation: Observation = self.source.seed(scope, summary=f"{title} {body}")
        return observation.external_id


class _FakeMessageHarness:
    """假消息的 harness。"""

    def __init__(self, clock: FakeClock) -> None:
        """造假消息。"""
        self.source = FakeMessages(clock=clock)

    async def seed(self, scope: Scope, *, text: str, at: datetime) -> str:
        """放一条在 ``at`` 的消息。"""
        return self.source.seed(scope, summary=text, at=at).external_id


class _FakeSelfMessengerHarness:
    """假发给自己的 harness。"""

    def __init__(self) -> None:
        """造假实现。"""
        self.source = FakeSelfMessenger()

    def delivered(self) -> list[tuple[str, str]]:
        """已送达的（收件人，文本）。"""
        return list(self.source.sent)


def _clock() -> FakeClock:
    """每个用例一个新时钟。"""
    return FakeClock(datetime(2026, 12, 1, 8, tzinfo=UTC))


class TestFakeCalendar(CalendarContract):
    """假日历过日历契约。"""

    async def make_calendar(self) -> CalendarHarness:
        """造假日历 harness。"""
        return _FakeCalendarHarness()


class TestFakeTodos(TodoContract):
    """假待办过待办契约。"""

    async def make_todos(self) -> TodoHarness:
        """造假待办 harness。"""
        return _FakeTodoHarness()


class TestFakeContacts(ContactContract):
    """假通讯录过通讯录契约。"""

    async def make_contacts(self) -> ContactHarness:
        """造假通讯录 harness。"""
        return _FakeContactHarness()


class TestFakeMailReader(ReaderContract):
    """假邮件读取器过读取器契约。"""

    async def make_reader(self) -> ReaderHarness:
        """造假邮件 harness。"""
        return _FakeReaderHarness(FakeMail(clock=_clock()))


class TestFakeDocReader(ReaderContract):
    """假文档读取器过读取器契约。"""

    async def make_reader(self) -> ReaderHarness:
        """造假文档 harness。"""
        return _FakeReaderHarness(FakeDocs(clock=_clock()))


class TestFakeMessages(MessageContract):
    """假消息过消息契约。"""

    async def make_messages(self) -> MessageHarness:
        """造假消息 harness。"""
        return _FakeMessageHarness(_clock())


class TestFakeSelfMessenger(SelfMessengerContract):
    """假发给自己过契约。"""

    async def make_messenger(self) -> SelfMessengerHarness:
        """造假实现 harness。"""
        return _FakeSelfMessengerHarness()
