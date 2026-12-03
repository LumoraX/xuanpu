"""外部来源的假实现（规范第 7.4 节）：照真实现的规矩办事，数据在内存里，按主人隔离。

- 日历只许主人一个人的日程（参与人只有主人自己）；待办只碰只派给主人的；否则 ``OutwardNotAllowed``；
- 读来的东西一律 ``EXTERNAL_LABEL``；
- ``seed`` 直接放进一条「来源那边已有的」数据（可以是别人参与的），``fail_next`` 让下一次调用抛错。
"""

from __future__ import annotations

from dataclasses import replace
from itertools import count
from typing import TYPE_CHECKING, Any

from server.kernel.connectors.sources import (
    Contact,
    ExternalEvent,
    ExternalTodo,
    Observation,
    OutwardNotAllowed,
    SearchUnavailable,
    SourceNotConnected,
    SourceWriteFailed,
)
from server.kernel.errors import NotFoundError
from server.kernel.scope import EXTERNAL_LABEL

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from datetime import datetime

    from server.kernel.connectors.sources import (
        EventDraft,
        EventPatch,
        PrimaryKind,
        SearchUnavailableReason,
        SourceKind,
        TodoDraft,
        TodoPatch,
    )
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope
    from tests.fakes.clock import Clock

_PRIMARY_KINDS = frozenset({"calendar", "todo", "contact"})


def _patched(current: Any, patch: Any) -> dict[str, Any]:
    """补丁里给了的字段（非 None）；``label`` 不改存着的标签（读回来总是外部内容）。"""
    return {name: value for name, value in vars(patch).items()
            if value is not None and name != "label" and hasattr(current, name)}


class _FakeSource:
    """各假来源共用的：来源 id、按主人分的数据、故障注入、id 生成。"""

    def __init__(self, source_id: str) -> None:
        """记下来源 id。"""
        self.source_id = source_id
        self._ids = count(1)
        self._failures: list[Exception] = []

    def fail_next(self, error: Exception) -> None:
        """让下一次调用抛 ``error``（如 ``ReauthRequired``、``SourceWriteFailed``）。"""
        self._failures.append(error)

    def _enter(self) -> None:
        """每次调用先看有没有注入的故障。"""
        if self._failures:
            raise self._failures.pop(0)

    def _new_id(self) -> str:
        """来源那边的新 id。"""
        return f"{self.source_id}-{next(self._ids)}"


class FakeCalendar(_FakeSource):
    """假日历：只许改主人一个人的日程。"""

    dedupes_client_id = True
    """按（主人，``client_id``）去重。"""

    def __init__(self, *, source_id: str = "fake.calendar",
                 owner_addresses: Iterable[str] = ()) -> None:
        """``owner_addresses`` 是主人自己的地址（参与人里出现它们不算别人）。"""
        super().__init__(source_id)
        self.owner_addresses = frozenset(owner_addresses)
        self._events: dict[str, dict[str, ExternalEvent]] = {}
        self._by_client: dict[tuple[str, str], str] = {}
        self.drafts: list[EventDraft] = []
        """收到过的新建草稿（测试看 ``client_id``、描述、时区）。"""
        self.patches: list[tuple[str, EventPatch]] = []
        """收到过的修改（外部 id，补丁）。"""

    def _only_owner(self, attendees: tuple[str, ...], organizer_is_owner: bool) -> bool:
        """参与人只有主人自己，且组织者是主人。"""
        return organizer_is_owner and all(a in self.owner_addresses for a in attendees)

    def seed(self, scope: Scope, *, title: str, start: datetime, end: datetime,
             attendees: tuple[str, ...] = (), organizer_is_owner: bool = True,
             all_day: bool = False, busy: bool = True) -> ExternalEvent:
        """放进一条来源那边已有的日程（可以有别的参与人）。"""
        event = ExternalEvent(self.source_id, self._new_id(), title, start, end, all_day,
                              attendees, organizer_is_owner, busy, ref=f"fake://{title}")
        self._events.setdefault(scope.owner_id, {})[event.external_id] = event
        return event

    def _get(self, scope: Scope, external_id: str) -> ExternalEvent:
        """取本主人的一条日程；没有抛 ``NotFoundError``。"""
        event = self._events.get(scope.owner_id, {}).get(external_id)
        if event is None:
            raise NotFoundError(f"日程 {external_id} 不存在")
        return event

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """与 [start, end) 有交叠的日程，按开始时间、id 升序。"""
        self._enter()
        found = [e for e in self._events.get(scope.owner_id, {}).values()
                 if e.start < end and e.end > start]
        return sorted(found, key=lambda e: (e.start, e.external_id))

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """取本主人的一条日程；没有返回 None。"""
        self._enter()
        return self._events.get(scope.owner_id, {}).get(external_id)

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """新建主人一个人的日程；同一主人同一 ``client_id`` 交回已有的那条。"""
        self._enter()
        self.drafts.append(draft)
        if draft.client_id is not None:
            known = self._by_client.get((scope.owner_id, draft.client_id))
            if known is not None:
                if known not in self._events.get(scope.owner_id, {}):
                    raise SourceWriteFailed(False, "这个 client_id 对应的日程已被删除")
                return self._events[scope.owner_id][known]
        if not self._only_owner(draft.attendees, draft.organizer_is_owner):
            raise OutwardNotAllowed("第一版只建你一个人的日程：有别的参与人，请你自己发邀请")
        if draft.end <= draft.start:
            raise ValueError("日程的结束要晚于开始")
        event = self.seed(scope, title=draft.title, start=draft.start, end=draft.end,
                          attendees=draft.attendees, all_day=draft.all_day, busy=draft.busy)
        if draft.client_id is not None:
            self._by_client[(scope.owner_id, draft.client_id)] = event.external_id
        return event

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """改主人一个人的日程；改完也必须只有主人一个人。"""
        self._enter()
        self.patches.append((external_id, patch))
        current = self._get(scope, external_id)
        if not self._only_owner(current.attendees, current.organizer_is_owner):
            raise OutwardNotAllowed("这个日程还有别人参与，第一版不替你改")
        updated = replace(current, **_patched(current, patch))
        if not self._only_owner(updated.attendees, updated.organizer_is_owner):
            raise OutwardNotAllowed("第一版不替你加别的参与人，请你自己发邀请")
        if updated.end <= updated.start:
            raise ValueError("日程的结束要晚于开始")
        self._events[scope.owner_id][external_id] = updated
        return updated

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """删主人一个人的日程。"""
        self._enter()
        current = self._get(scope, external_id)
        if not self._only_owner(current.attendees, current.organizer_is_owner):
            raise OutwardNotAllowed("这个日程还有别人参与，第一版不替你删")
        del self._events[scope.owner_id][external_id]


class FakeTodos(_FakeSource):
    """假待办：只碰只派给主人的。"""

    dedupes_client_id = True
    """按（主人，``client_id``）去重。"""

    def __init__(self, *, source_id: str = "fake.todo") -> None:
        """空待办。"""
        super().__init__(source_id)
        self._by_client: dict[tuple[str, str], str] = {}
        self._todos: dict[str, dict[str, ExternalTodo]] = {}
        self.drafts: list[TodoDraft] = []
        """收到过的新建草稿。"""
        self.patches: list[tuple[str, TodoPatch]] = []
        """收到过的修改（外部 id，补丁）。"""

    def seed(self, scope: Scope, *, title: str, due: datetime | None = None, done: bool = False,
             assigned_to_owner_only: bool = True) -> ExternalTodo:
        """放进一条来源那边已有的待办（可以不只派给主人）。"""
        todo = ExternalTodo(self.source_id, self._new_id(), title, due, done,
                            assigned_to_owner_only, ref=f"fake://{title}")
        self._todos.setdefault(scope.owner_id, {})[todo.external_id] = todo
        return todo

    def _mine(self, scope: Scope, external_id: str) -> ExternalTodo:
        """取本主人只派给他的待办；没有抛 ``NotFoundError``，派给了别人抛 ``OutwardNotAllowed``。"""
        todo = self._todos.get(scope.owner_id, {}).get(external_id)
        if todo is None:
            raise NotFoundError(f"待办 {external_id} 不存在")
        if not todo.assigned_to_owner_only:
            raise OutwardNotAllowed("这条待办不只派给你，第一版不替你动")
        return todo

    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]:
        """列出待办，按 id 升序。"""
        self._enter()
        todos = self._todos.get(scope.owner_id, {}).values()
        return sorted((t for t in todos if include_done or not t.done),
                      key=lambda t: t.external_id)

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """新建只派给主人的待办；同一主人同一 ``client_id`` 交回已有的那条。"""
        self._enter()
        self.drafts.append(draft)
        if not draft.assigned_to_owner_only:
            raise OutwardNotAllowed("第一版只建派给你自己的待办")
        if draft.client_id is not None:
            known = self._by_client.get((scope.owner_id, draft.client_id))
            if known is not None and known in self._todos.get(scope.owner_id, {}):
                return self._todos[scope.owner_id][known]
        todo = self.seed(scope, title=draft.title, due=draft.due, done=draft.done)
        if draft.client_id is not None:
            self._by_client[(scope.owner_id, draft.client_id)] = todo.external_id
        return todo

    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo:
        """改；不能改成派给别人。"""
        self._enter()
        self.patches.append((external_id, patch))
        current = self._mine(scope, external_id)
        if patch.assigned_to_owner_only is False:
            raise OutwardNotAllowed("第一版不替你把待办派给别人")
        updated = replace(current, **_patched(current, patch))
        self._todos[scope.owner_id][external_id] = updated
        return updated

    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo:
        """标为完成。"""
        self._enter()
        updated = replace(self._mine(scope, external_id), done=True)
        self._todos[scope.owner_id][external_id] = updated
        return updated

    async def delete_todo(self, scope: Scope, external_id: str) -> None:
        """删。"""
        self._enter()
        self._mine(scope, external_id)
        del self._todos[scope.owner_id][external_id]


class FakeContacts(_FakeSource):
    """假通讯录（只读）。"""

    def __init__(self, *, source_id: str = "fake.contact") -> None:
        """空通讯录。"""
        super().__init__(source_id)
        self._contacts: dict[str, dict[str, Contact]] = {}

    def seed(self, scope: Scope, *, name: str, emails: tuple[str, ...] = (),
             phones: tuple[str, ...] = (), org: str | None = None) -> Contact:
        """放进一个人。"""
        contact = Contact(self.source_id, self._new_id(), name, emails, phones, org,
                          ref=f"fake://{name}")
        self._contacts.setdefault(scope.owner_id, {})[contact.external_id] = contact
        return contact

    async def list_contacts(self, scope: Scope, *, query: str | None = None,
                            limit: int = 100) -> list[Contact]:
        """名字或邮箱里含 ``query`` 的（不分大小写），按 id 升序。"""
        self._enter()
        needle = (query or "").casefold()
        found = [c for c in self._contacts.get(scope.owner_id, {}).values()
                 if needle in c.name.casefold() or any(needle in e.casefold() for e in c.emails)]
        return sorted(found, key=lambda c: c.external_id)[:limit]

    async def get_contact(self, scope: Scope, external_id: str) -> Contact | None:
        """按 id 取；没有返回 None。"""
        self._enter()
        return self._contacts.get(scope.owner_id, {}).get(external_id)


class _FakeObservations(_FakeSource):
    """存摘要的假读取器：邮件、文档、消息共用。"""

    kind = "item"

    def __init__(self, source_id: str, clock: Clock) -> None:
        """空收件箱；``clock`` 给读的时间（必须注入）。"""
        super().__init__(source_id)
        self._clock = clock
        self._items: dict[str, dict[str, tuple[Observation, datetime]]] = {}

    def seed(self, scope: Scope, *, summary: str, ref: str | None = None,
             at: datetime | None = None) -> Observation:
        """放进一条；``at`` 是它在来源那边的时间（缺省为现在）。"""
        external_id = self._new_id()
        observation = Observation(self.source_id, external_id, self.kind, summary,
                                  ref or f"fake://{external_id}", self._clock.now,
                                  EXTERNAL_LABEL)
        self._items.setdefault(scope.owner_id, {})[external_id] = (observation,
                                                                   at or self._clock.now)
        return observation

    def _read(self, observation: Observation) -> Observation:
        """读出来的副本：读的时间是现在，标签总是外部内容。"""
        return replace(observation, fetched_at=self._clock.now, label=EXTERNAL_LABEL)

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """摘要里含 ``query`` 的（不分大小写），按 id 升序。"""
        self._enter()
        needle = query.casefold()
        found = [o for o, _ in self._items.get(scope.owner_id, {}).values()
                 if needle in o.summary.casefold()]
        return [self._read(o) for o in sorted(found, key=lambda o: o.external_id)[:limit]]

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一条的摘要；没有抛 ``NotFoundError``。"""
        self._enter()
        item = self._items.get(scope.owner_id, {}).get(external_id)
        if item is None:
            raise NotFoundError(f"{self.kind} {external_id} 不存在")
        return self._read(item[0])


class FakeMail(_FakeObservations):
    """假邮件读取器。"""

    kind = "mail"

    def __init__(self, *, source_id: str = "fake.mail", clock: Clock) -> None:
        """空邮箱。"""
        super().__init__(source_id, clock)


class FakeDocs(_FakeObservations):
    """假文档读取器。"""

    kind = "doc"

    def __init__(self, *, source_id: str = "fake.doc", clock: Clock) -> None:
        """空文档库。"""
        super().__init__(source_id, clock)


class FakeMessages(_FakeObservations):
    """假消息读取器。"""

    kind = "message"

    def __init__(self, *, source_id: str = "fake.message", clock: Clock) -> None:
        """空消息。"""
        super().__init__(source_id, clock)

    async def list_recent(self, scope: Scope, *, since: datetime,
                          limit: int = 50) -> list[Observation]:
        """``since`` 之后的消息，最新的在前。"""
        self._enter()
        found = [(at, o) for o, at in self._items.get(scope.owner_id, {}).values() if at > since]
        found.sort(key=lambda pair: (pair[0], pair[1].external_id), reverse=True)
        return [self._read(o) for _, o in found[:limit]]


class FakeSelfMessenger(_FakeSource):
    """假「发给自己」：只记下来。"""

    def __init__(self, *, source_id: str = "fake.self_message") -> None:
        """空记录。"""
        super().__init__(source_id)
        self.sent: list[tuple[str, str]] = []

    async def send_to_self(self, scope: Scope, text: str) -> str:
        """发给主人自己；空消息抛 ``ValueError``。"""
        self._enter()
        if not text.strip():
            raise ValueError("不能发空消息")
        self.sent.append((scope.owner_id, text))
        return self._new_id()


class FakeWebSearch(_FakeSource):
    """假联网搜索：按查询词给预设结果。"""

    def __init__(self, results: Mapping[str, list[tuple[str, str]]], *,
                 unavailable: SearchUnavailableReason | None = None,
                 clock: Clock) -> None:
        """``results``：查询词 →（摘要，链接）列表；``unavailable`` 给了就一律抛 ``SearchUnavailable``。"""
        super().__init__("fake.web_search")
        self._results = dict(results)
        self.unavailable = unavailable
        self._clock = clock
        self.queries: list[tuple[str, str, UsagePurpose]] = []
        self.labels: list[tuple[Label, ...] | None] = []
        """每次搜索调用方传来的标签（没传记 None），按调用先后。"""

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """搜一次；结果一律外部内容；记下调用方传来的标签。"""
        self._enter()
        if self.unavailable is not None:
            raise SearchUnavailable(self.unavailable)
        self.queries.append((scope.owner_id, query, purpose))
        self.labels.append(None if labels is None else tuple(labels))
        return [Observation(self.source_id, f"{query}#{i}", "web", summary, url, self._clock.now,
                            EXTERNAL_LABEL)
                for i, (summary, url) in enumerate(self._results.get(query, []), start=1)]


class FakeSourceDirectory:
    """假来源目录：按主人记连了哪些来源、哪家为准。"""

    def __init__(self) -> None:
        """空目录。"""
        self._by_id: dict[str, object] = {}
        self._connected: dict[tuple[str, str], list[str]] = {}
        self._primary: dict[tuple[str, str], str] = {}

    def connect(self, owner_id: str, kind: SourceKind, source: Any, *,
                primary: bool = False) -> None:
        """给某位主人接上一个来源；``primary`` 只对日历、待办、通讯录有意义。"""
        if primary and kind not in _PRIMARY_KINDS:
            raise ValueError(f"{kind} 没有「以哪家为准」")
        source_id: str = source.source_id
        self._by_id[source_id] = source
        ids = self._connected.setdefault((owner_id, kind), [])
        if source_id not in ids:
            ids.append(source_id)
        if primary:
            self._primary[(owner_id, kind)] = source_id

    async def primary(self, scope: Scope, kind: PrimaryKind) -> str | None:
        """这一类以哪一家为准；没连返回 None。"""
        return self._primary.get((scope.owner_id, kind))

    async def sources(self, scope: Scope, kind: SourceKind) -> list[str]:
        """这一类全部接上的来源，按接上的先后。"""
        return list(self._connected.get((scope.owner_id, kind), []))

    def get(self, source_id: str) -> object:
        """取具体来源；没有抛 ``NotFoundError``。"""
        source = self._by_id.get(source_id)
        if source is None:
            raise NotFoundError(f"来源 {source_id} 没接上")
        return source

    def require(self, scope: Scope, kind: SourceKind) -> str:
        """这一类为准的（或第一个）来源；没连抛 ``SourceNotConnected``。"""
        primary = self._primary.get((scope.owner_id, kind))
        ids = self._connected.get((scope.owner_id, kind), [])
        if primary is None and not ids:
            raise SourceNotConnected(kind)
        return primary or ids[0]
