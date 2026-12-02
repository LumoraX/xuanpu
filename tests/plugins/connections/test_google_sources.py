"""Google 来源的测试：Task 1 的契约套件 + 假 Google 回放 + Google 特有的行为。"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
import pytest

from plugins.connections._common.errors import SourceUnavailable, is_uncertain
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
    SourceWriteFailed,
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

    supports_client_id = False  # Google Tasks 没有幂等创建接口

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


async def test_patch_adding_non_owner_attendee_refused_no_write() -> None:
    """改自己的日程时补丁想加别人：被拒，对方一次写请求都没有。"""
    h = _CalHarness()
    created = await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR,
                                                        attendees=("a@x.com",)))
    before = h.write_calls()
    with pytest.raises(OutwardNotAllowed):
        await h.source.update_event(A, created.external_id,
                                    EventPatch(attendees=("a@x.com", "wang@x.com")))
    assert h.write_calls() == before


async def test_write_5xx_and_timeout_are_uncertain_without_retry() -> None:
    """写遇 5xx 或超时：结果不明（``is_uncertain``），不自动重发，只有一次写请求到对方。"""
    h = _CalHarness()
    h.env.fake.fail_once("POST", "/events", 500)
    with pytest.raises(SourceWriteFailed) as info:
        await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR, attendees=("a@x.com",)))
    assert is_uncertain(info.value)
    assert len(h.env.fake.writes()) == 1
    created = await h.source.create_event(A, EventDraft("会2", T0, T0 + HOUR))
    h.env.fake.fail_once("DELETE", "/events/", httpx.ReadTimeout("slow"))
    before = len(h.env.fake.writes())
    with pytest.raises(SourceWriteFailed) as info2:
        await h.source.delete_event(A, created.external_id)
    assert is_uncertain(info2.value)
    assert len(h.env.fake.writes()) == before + 1


async def test_read_5xx_is_not_uncertain_write() -> None:
    """读遇 5xx 是可重试的读失败，不是写失败。"""
    h = _CalHarness()
    h.env.fake.fail_once("GET", "/events", 503)
    with pytest.raises(SourceUnavailable) as info:
        await h.source.list_events(A, start=T0, end=T0 + HOUR)
    assert info.value.retryable


async def test_list_events_follows_pages() -> None:
    """日程列表跟着 nextPageToken 翻完所有页；一次操作只取一次授权。"""
    h = _CalHarness()
    h.env.fake.page_size = 2
    for n in range(5):
        await h.seed(A, title=f"e{n}", start=T0 + n * HOUR, end=T0 + (n + 1) * HOUR)
    events = await h.source.list_events(A, start=T0 - HOUR, end=T0 + 10 * HOUR)
    assert [e.title for e in events] == ["e0", "e1", "e2", "e3", "e4"]
    pages = [r for r in h.env.fake.requests if r.method == "GET"]
    assert len(pages) == 3


async def test_page_cap_raises_not_truncates() -> None:
    """翻页超过上限：报 ``SourceUnavailable``，不悄悄截断。"""
    h = _TodoHarness()
    h.env.fake.page_size = 1
    for n in range(25):
        h.env.fake.put_task("a@x.com", f"t{n}")
    with pytest.raises(SourceUnavailable, match="页"):
        await h.source.list_todos(A)


async def test_contacts_and_mail_stop_at_limit() -> None:
    """通讯录、邮件分页取到 limit 为止。"""
    c = _ContactHarness()
    c.env.fake.page_size = 2
    for n in range(5):
        c.env.fake.put_person("a@x.com", f"人{n}", f"p{n}@x.com")
    assert len(await c.source.list_contacts(A, limit=4)) == 4
    assert len(await c.source.list_contacts(A, limit=100)) == 5
    m = _MailHarness()
    m.env.fake.page_size = 2
    for n in range(5):
        m.env.fake.put_message("a@x.com", subject=f"信{n}", body="正文")
    assert len(await m.source.search(A, "信", limit=3)) == 3


async def test_single_grant_lookup_per_operation() -> None:
    """改一条日程（读回加写）只向宿主取一次授权。"""
    h = _CalHarness()
    created = await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    calls = 0
    inner = h.env.grants

    async def counting(scope: Scope, *, refresh: bool = False) -> Grant:
        """数取授权的次数。"""
        nonlocal calls
        calls += 1
        return await inner(scope, refresh=refresh)

    src = GoogleCalendar(h.env.http, counting, clock=_clock)
    await src.update_event(A, created.external_id, EventPatch(title="改"))
    assert calls == 1


async def test_create_with_client_id_uses_custom_id_notes_and_timezone() -> None:
    """带 client_id：请求体的 id 是它的 sha256 十六进制；notes 进 description；timezone 进 start/end.timeZone。"""
    h = _CalHarness()
    draft = EventDraft("会", T0, T0 + HOUR, attendees=("a@x.com",), client_id="cli-9",
                       notes="议程：预算", timezone="Asia/Shanghai")
    created = await h.source.create_event(A, draft)
    body = json.loads(next(r for r in h.env.fake.requests if r.method == "POST").content)
    expected = hashlib.sha256(b"cli-9").hexdigest()
    assert body["id"] == expected and created.external_id == expected
    assert body["description"] == "议程：预算"
    assert body["start"]["timeZone"] == "Asia/Shanghai"
    assert body["end"]["timeZone"] == "Asia/Shanghai"


async def test_create_without_client_id_has_no_custom_id() -> None:
    """不带 client_id：请求体没有 id，也没有 description 与 timeZone。"""
    h = _CalHarness()
    await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    body = json.loads(next(r for r in h.env.fake.requests if r.method == "POST").content)
    assert "id" not in body and "description" not in body
    assert "timeZone" not in body["start"]


async def test_create_409_reads_back_and_cancelled_raises() -> None:
    """409：读回已有的那条交回；读回是已取消的：不可重试的 SourceWriteFailed，写明已被删除。"""
    h = _CalHarness()
    draft = EventDraft("会", T0, T0 + HOUR, client_id="cli-1")
    first = await h.source.create_event(A, draft)
    again = await h.source.create_event(A, draft)
    assert again.external_id == first.external_id
    assert [m for m, p in h.env.fake.calls if m == "POST" and "/events" in p] == ["POST"] * 2
    h.env.fake.box("a@x.com").events[first.external_id]["status"] = "cancelled"
    with pytest.raises(SourceWriteFailed) as exc:
        await h.source.create_event(A, draft)
    assert exc.value.retryable is False
    assert "已被删除" in str(exc.value)


async def test_get_event_cancelled_or_404_is_none() -> None:
    """get_event：404 与 status=cancelled 都是 None。"""
    h = _CalHarness()
    seeded = await h.seed(A, title="x", start=T0, end=T0 + HOUR)
    h.env.fake.box("a@x.com").events[seeded.external_id]["status"] = "cancelled"
    assert await h.source.get_event(A, seeded.external_id) is None
    assert await h.source.get_event(A, "nope") is None


async def test_invalid_timezone_never_reaches_google() -> None:
    """不认识的时区：构造草稿就抛 ValueError，对方一个请求都没有。"""
    h = _CalHarness()
    with pytest.raises(ValueError, match="时区"):
        EventDraft("会", T0, T0 + HOUR, timezone="Mars/Olympus")
    with pytest.raises(ValueError, match="时区"):
        EventPatch(timezone="Nope")
    assert h.env.fake.calls == []


async def test_tasks_notes_in_create_and_patch() -> None:
    """Google Tasks：notes 写进任务的 notes（建与改）。"""
    h = _TodoHarness()
    created = await h.source.create_todo(A, TodoDraft("交报告", notes="含附录"))
    await h.source.update_todo(A, created.external_id, TodoPatch(notes="改了"))
    post = next(r for r in h.env.fake.requests if r.method == "POST")
    patch = next(r for r in h.env.fake.requests if r.method == "PATCH")
    assert json.loads(post.content)["notes"] == "含附录"
    assert json.loads(patch.content) == {"notes": "改了"}
    assert GoogleTasks.dedupes_client_id is False
    assert GoogleCalendar.dedupes_client_id is True


async def test_malformed_2xx_write_is_uncertain() -> None:
    """写回了 2xx 却读不懂（缺字段）：按结果不明报，不当作失败或成功，也不重发。"""
    h = _CalHarness()
    h.env.fake.fail_once("POST", "/events", 200)
    with pytest.raises(SourceWriteFailed) as info:
        await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    assert is_uncertain(info.value)
    assert not info.value.retryable
    assert len(h.env.fake.writes()) == 1
    t = _TodoHarness()
    t.env.fake.fail_once("POST", "/tasks", 200)
    with pytest.raises(SourceWriteFailed) as todo:
        await t.source.create_todo(A, TodoDraft("买菜"))
    assert is_uncertain(todo.value)


async def test_dropped_connection_after_send_is_uncertain() -> None:
    """写发出之后连接断了（不是连不上）：结果不明。"""
    h = _CalHarness()
    h.env.fake.fail_once("POST", "/events", httpx.RemoteProtocolError("closed"))
    with pytest.raises(SourceWriteFailed) as info:
        await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    assert is_uncertain(info.value)


def _last_patch(h: _CalHarness) -> dict[str, object]:
    """最后一次发到对方的 PATCH 请求体。"""
    patches = [r for r in h.env.fake.requests if r.method == "PATCH"]
    body: dict[str, object] = json.loads(patches[-1].content)
    return body


async def test_patch_times_keeps_all_day_and_zone() -> None:
    """只改时间：全天的还是全天，定时的沿用原来的时区；只给全天或时区不给时间就拒，零次写。"""
    h = _CalHarness()
    holiday = h.env.fake.put_event("a@x.com", {
        "summary": "休假", "start": {"date": "2026-12-02"}, "end": {"date": "2026-12-03"}})
    await h.source.update_event(A, holiday["id"], EventPatch(
        start=datetime(2026, 12, 4, tzinfo=UTC), end=datetime(2026, 12, 5, tzinfo=UTC)))
    assert _last_patch(h)["start"] == {"date": "2026-12-04"}
    meeting = h.env.fake.put_event("a@x.com", {
        "summary": "会", "start": {"dateTime": "2026-12-02T09:00:00+08:00",
                                  "timeZone": "Asia/Shanghai"},
        "end": {"dateTime": "2026-12-02T10:00:00+08:00", "timeZone": "Asia/Shanghai"}})
    await h.source.update_event(A, meeting["id"], EventPatch(start=T0, end=T0 + HOUR))
    assert _last_patch(h)["start"] == {"dateTime": T0.isoformat(), "timeZone": "Asia/Shanghai"}
    before = len(h.env.fake.writes())
    for patch in (EventPatch(all_day=True), EventPatch(timezone="Asia/Tokyo"),
                  EventPatch(start=T0)):
        with pytest.raises(ValueError):
            await h.source.update_event(A, meeting["id"], patch)
    assert len(h.env.fake.writes()) == before
