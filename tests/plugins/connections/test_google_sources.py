"""Google 来源的测试：Task 1 的契约套件 + 假 Google 回放 + Google 特有的行为。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
import pytest

from plugins.connections._common.grants import Grant
from plugins.connections._common.http import make_client
from plugins.connections.google.client import GOOGLE_HOSTS
from plugins.connections.google.mapping import (
    contact_from_google,
    event_from_google,
    todo_from_google,
)
from plugins.connections.google.sources import (
    GoogleCalendar,
    GoogleContacts,
    GoogleDocs,
    GoogleMail,
    GoogleTasks,
)
from server.kernel.connectors.sources import (
    EventDraft,
    EventPatch,
    OutwardNotAllowed,
    ReauthRequired,
    TodoDraft,
    TodoPatch,
)
from server.kernel.scope import EXTERNAL_LABEL
from tests.contracts.sources_suite import (
    HOUR,
    T0,
    A,
    B,
    CalendarContract,
    ContactContract,
    ReaderContract,
    TodoContract,
)
from tests.plugins.connections.fake_google import FakeGoogle

if TYPE_CHECKING:
    from server.kernel.connectors.sources import (
        CalendarSource,
        Contact,
        ContactSource,
        DocReader,
        ExternalEvent,
        ExternalTodo,
        MailReader,
        TodoSource,
    )
    from server.kernel.scope import Scope
    from tests.contracts.sources_suite import (
        CalendarHarness,
        ContactHarness,
        ReaderHarness,
        TodoHarness,
    )

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
ACCOUNTS = {"own_a": ("token-a", "a@x.com"), "own_b": ("token-b", "b@x.com")}


class _Grants:
    """按主人返回固定授权；``refresh=True`` 时换一枚新令牌（记次数）。"""

    def __init__(self, fake: FakeGoogle) -> None:
        """记下假 Google，刷新时往里登记新令牌。"""
        self.fake = fake
        self.refreshes = 0

    async def __call__(self, scope: Scope, *, refresh: bool = False) -> Grant:
        """返回授权。"""
        token, email = ACCOUNTS[scope.owner_id]
        if refresh:
            self.refreshes += 1
            token = f"{token}-r{self.refreshes}"
            self.fake.tokens[token] = email
        return Grant(f"con_{scope.owner_id}", token, (email,), email)


class _Env:
    """一套假 Google + 客户端 + 授权。"""

    def __init__(self) -> None:
        """客户端走出口白名单，传输是假 Google。"""
        self.fake = FakeGoogle()
        self.grants = _Grants(self.fake)
        self.http = make_client(GOOGLE_HOSTS, timeout=5,
                                transport=httpx.MockTransport(self.fake.handler))

    def args(self) -> tuple[httpx.AsyncClient, _Grants]:
        """各来源的前两个构造参数。"""
        return self.http, self.grants


def _clock() -> datetime:
    """固定时钟。"""
    return NOW


class _CalHarness:
    """日历 harness。"""

    me = "a@x.com"

    def __init__(self) -> None:
        """造环境与日历。"""
        self.env = _Env()
        self.source: CalendarSource = GoogleCalendar(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str, start: datetime, end: datetime,
                   attendees: tuple[str, ...] = (),
                   organizer_is_owner: bool = True) -> ExternalEvent:
        """直接放进假 Google。"""
        owner = ACCOUNTS[scope.owner_id][1]
        item = self.env.fake.put_event(owner, {
            "summary": title, "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": end.isoformat()},
            "organizer": {"email": owner if organizer_is_owner else "wang@x.com",
                          "self": organizer_is_owner},
            "attendees": [{"email": a, "self": a.lower() == owner} for a in attendees]})
        return event_from_google(item, source_id="google.calendar", owner_ids=(owner,))

    def write_calls(self) -> int:
        """到对方的写请求数。"""
        return len(self.env.fake.writes())


class TestGoogleCalendar(CalendarContract):
    """日历过契约。"""

    async def make_calendar(self) -> CalendarHarness:
        """造 harness。"""
        return _CalHarness()


class _TodoHarness:
    """待办 harness。"""

    def __init__(self) -> None:
        """造环境与待办。"""
        self.env = _Env()
        self.source: TodoSource = GoogleTasks(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str,
                   assigned_to_owner_only: bool = True) -> ExternalTodo:
        """直接放进假 Google。"""
        item = self.env.fake.put_task(ACCOUNTS[scope.owner_id][1], title,
                                      assigned=not assigned_to_owner_only)
        return todo_from_google(item, source_id="google.todo")

    def write_calls(self) -> int:
        """到对方的写请求数。"""
        return len(self.env.fake.writes())


class TestGoogleTasks(TodoContract):
    """待办过契约。"""

    async def make_todos(self) -> TodoHarness:
        """造 harness。"""
        return _TodoHarness()


class _ContactHarness:
    """通讯录 harness。"""

    def __init__(self) -> None:
        """造环境与通讯录。"""
        self.env = _Env()
        self.source: ContactSource = GoogleContacts(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, name: str, email: str) -> Contact:
        """直接放进假 Google。"""
        item = self.env.fake.put_person(ACCOUNTS[scope.owner_id][1], name, email)
        return contact_from_google(item, source_id="google.contact")


class TestGoogleContacts(ContactContract):
    """通讯录过契约。"""

    async def make_contacts(self) -> ContactHarness:
        """造 harness。"""
        return _ContactHarness()


class _MailHarness:
    """邮件 harness。"""

    def __init__(self) -> None:
        """造环境与邮件。"""
        self.env = _Env()
        self.source: MailReader | DocReader = GoogleMail(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str, body: str) -> str:
        """直接放进假 Google。"""
        return self.env.fake.put_message(ACCOUNTS[scope.owner_id][1], subject=title, body=body)


class TestGoogleMail(ReaderContract):
    """邮件过契约。"""

    async def make_reader(self) -> ReaderHarness:
        """造 harness。"""
        return _MailHarness()


class _DocHarness:
    """文档 harness。"""

    def __init__(self) -> None:
        """造环境与文档。"""
        self.env = _Env()
        self.source: MailReader | DocReader = GoogleDocs(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str, body: str) -> str:
        """直接放进假 Google。"""
        return self.env.fake.put_file(ACCOUNTS[scope.owner_id][1], name=title, body=body)


class TestGoogleDocs(ReaderContract):
    """文档过契约。"""

    async def make_reader(self) -> ReaderHarness:
        """造 harness。"""
        return _DocHarness()


async def test_all_day_and_case_insensitive_owner() -> None:
    """全天日程带时区、``all_day=True``；参与人 ``A@X.com`` 认作主人，可以改。"""
    h = _CalHarness()
    item = h.env.fake.put_event("a@x.com", {
        "summary": "休假", "start": {"date": "2026-12-02"}, "end": {"date": "2026-12-03"},
        "attendees": [{"email": "A@X.com", "self": False}]})
    events = await h.source.list_events(A, start=datetime(2026, 12, 1, tzinfo=UTC),
                                        end=datetime(2026, 12, 5, tzinfo=UTC))
    assert len(events) == 1
    got = events[0]
    assert got.all_day
    assert got.start == datetime(2026, 12, 2, tzinfo=UTC)
    assert got.start.tzinfo is not None
    assert got.attendees == ("A@X.com",)
    moved = await h.source.update_event(A, item["id"], EventPatch(title="长假"))
    assert moved.title == "长假"
    # 草稿里的参与人写法不同也认得
    created = await h.source.create_event(A, EventDraft("写周报", T0, T0 + HOUR,
                                                        attendees=("A@x.COM",)))
    assert created.external_id


async def test_requests_use_send_updates_none() -> None:
    """建、改、删的请求都带 ``sendUpdates=none``；创建体里没有参与人。"""
    h = _CalHarness()
    created = await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR, attendees=("a@x.com",)))
    await h.source.update_event(A, created.external_id, EventPatch(title="改"))
    await h.source.delete_event(A, created.external_id)
    writes = [r for r in h.env.fake.requests
              if r.method in ("POST", "PATCH", "DELETE") and "/calendar/" in r.url.path]
    assert [r.method for r in writes] == ["POST", "PATCH", "DELETE"]
    assert all(r.url.params.get("sendUpdates") == "none" for r in writes)
    assert b"attendees" not in writes[0].content


async def test_expired_token_refreshes_once() -> None:
    """令牌过期：换一次授权后成功，只刷新一次；仍被拒则要求重新授权。"""
    h = _CalHarness()
    h.env.fake.expire("token-a")
    await h.source.list_events(A, start=T0, end=T0 + HOUR)
    assert h.env.grants.refreshes == 1
    h2 = _CalHarness()
    h2.env.fake.expire("token-a")
    h2.env.fake.expire("token-a-r1")
    with pytest.raises(ReauthRequired):
        await h2.source.list_events(A, start=T0, end=T0 + HOUR)


async def test_mail_summary_clips_long_body() -> None:
    """5,000 字正文：摘要里正文部分不超过 300 字，且不含全文。"""
    h = _MailHarness()
    body = "很长的正文" * 1000
    mid = h.env.fake.put_message("a@x.com", subject="年报", body=body)
    got = await h.source.get_summary(A, mid)
    assert "年报" in got.summary
    assert got.summary.startswith("Wang <wang@x.com>")
    assert got.ref == f"https://mail.google.com/mail/u/0/#all/{mid}"
    body_part = got.summary.split(" · ")[-1]
    assert 0 < len(body_part) <= 300
    assert len(got.summary) < 600
    assert body not in got.summary
    assert got.fetched_at == NOW
    assert got.label == EXTERNAL_LABEL


async def test_docs_query_escaping_and_summary() -> None:
    """云端硬盘查询里的单引号与反斜杠被转义；摘要含标题、所有者、修改时间；ref 是链接。"""
    h = _DocHarness()
    fid = h.env.fake.put_file("a@x.com", name="it's a \\ plan", body="x")
    hits = await h.source.search(A, "it's a \\ plan")
    assert [o.external_id for o in hits] == [fid]
    q = h.env.fake.requests[-1].url.params["q"]
    assert q == "fullText contains 'it\\'s a \\\\ plan' and trashed=false"
    assert hits[0].ref.startswith("https://docs.google.com/")
    assert "Me" in hits[0].summary
    assert "2026-11-30" in hits[0].summary


async def test_tasks_patch_and_assigned_flags() -> None:
    """派给别人的待办 ``assigned_to_owner_only=False``；改标题与完成状态落到对方。"""
    h = _TodoHarness()
    shared = await h.seed(A, title="团队", assigned_to_owner_only=False)
    assert not shared.assigned_to_owner_only
    mine = await h.source.create_todo(A, TodoDraft("交报告", due=T0))
    assert mine.assigned_to_owner_only
    assert mine.due == T0
    renamed = await h.source.update_todo(A, mine.external_id, TodoPatch(title="交年报"))
    assert renamed.title == "交年报"
    with pytest.raises(OutwardNotAllowed):
        await h.source.update_todo(A, shared.external_id, TodoPatch(title="x"))
    assert B.owner_id == "own_b"
