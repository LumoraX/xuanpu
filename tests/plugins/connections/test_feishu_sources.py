"""飞书来源的测试：契约套件 + 假飞书回放 + 飞书特有的行为。"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import httpx
import pytest

from plugins.connections._common.errors import SourceUnavailable, TokenRejected, is_uncertain
from plugins.connections._common.grants import Grant
from plugins.connections._common.http import make_client
from plugins.connections._common.oauth import OAuthApp
from plugins.connections.feishu.client import FEISHU_HOSTS, check_feishu
from plugins.connections.feishu.mapping import contact_from_feishu, todo_from_feishu
from plugins.connections.feishu.sources import (
    FeishuCalendar,
    FeishuContacts,
    FeishuDocs,
    FeishuMail,
    FeishuMessages,
    FeishuSelfMessenger,
    FeishuTasks,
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
from server.kernel.errors import NotFoundError
from server.kernel.scope import EXTERNAL_LABEL
from tests.contracts.sources_suite import (
    HOUR,
    T0,
    A,
    B,
    CalendarContract,
    ContactContract,
    MessageContract,
    ReaderContract,
    SelfMessengerContract,
    TodoContract,
)
from tests.plugins.connections.fake_feishu import FakeFeishu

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
    from tests.contracts.sources_suite import (
        CalendarHarness,
        ContactHarness,
        MessageHarness,
        ReaderHarness,
        SelfMessengerHarness,
        TodoHarness,
    )

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
ACCOUNTS = {"own_a": ("token-a", "ou_a", "a@x.com"), "own_b": ("token-b", "ou_b", "b@x.com")}
APP = OAuthApp("app-id", "app-secret", "https://xp.example/cb")


class _Grants:
    """按主人返回固定授权（open_id 打头）；``refresh=True`` 时换一枚新令牌（记次数）。"""

    def __init__(self, fake: FakeFeishu) -> None:
        """记下假飞书，刷新时往里登记新令牌。"""
        self.fake = fake
        self.refreshes = 0

    async def __call__(self, scope: Scope, *, refresh: bool = False) -> Grant:
        """返回授权。"""
        token, open_id, email = ACCOUNTS[scope.owner_id]
        if refresh:
            self.refreshes += 1
            token = f"{token}-r{self.refreshes}"
            self.fake.tokens[token] = open_id
        return Grant(f"con_{scope.owner_id}", token, (open_id, email), email)


class _Env:
    """一套假飞书 + 客户端 + 授权。"""

    def __init__(self) -> None:
        """客户端走出口白名单，传输是假飞书。"""
        self.fake = FakeFeishu()
        self.grants = _Grants(self.fake)
        self.http = make_client(FEISHU_HOSTS, timeout=5,
                                transport=httpx.MockTransport(self.fake.handler))

    def args(self) -> tuple[httpx.AsyncClient, _Grants]:
        """各来源的前两个构造参数。"""
        return self.http, self.grants


def _clock() -> datetime:
    """固定时钟。"""
    return NOW


async def _app() -> OAuthApp:
    """平台应用的凭据。"""
    return APP


class _CalHarness:
    """日历 harness。"""

    me = "ou_a"

    def __init__(self) -> None:
        """造环境与日历。"""
        self.env = _Env()
        self.source: CalendarSource = FeishuCalendar(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str, start: datetime, end: datetime,
                   attendees: tuple[str, ...] = (),
                   organizer_is_owner: bool = True) -> ExternalEvent:
        """直接放进假飞书，再经来源读回。"""
        owner = ACCOUNTS[scope.owner_id][1]
        item = self.env.fake.put_event(owner, title=title, start=start, end=end,
                                       attendees=attendees, organizer_mine=organizer_is_owner)
        events = await self.source.list_events(scope, start=start - HOUR, end=end + HOUR)
        return next(e for e in events if e.external_id == item["event_id"])

    def write_calls(self) -> int:
        """到对方的写请求数。"""
        return len(self.env.fake.writes())


class TestFeishuCalendar(CalendarContract):
    """日历过契约。"""

    deleted_client_id_raises = False  # 飞书删除后重复 idempotency_key 的行为未核实

    async def make_calendar(self) -> CalendarHarness:
        """造 harness。"""
        return _CalHarness()


class _TodoHarness:
    """待办 harness。"""

    def __init__(self) -> None:
        """造环境与待办。"""
        self.env = _Env()
        self.source: TodoSource = FeishuTasks(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str,
                   assigned_to_owner_only: bool = True) -> ExternalTodo:
        """直接放进假飞书。"""
        _, open_id, email = ACCOUNTS[scope.owner_id]
        item = self.env.fake.put_task(open_id, title, assigned_to_others=not assigned_to_owner_only)
        return todo_from_feishu(item, source_id="feishu.todo", owner_ids=(open_id, email))

    def write_calls(self) -> int:
        """到对方的写请求数。"""
        return len(self.env.fake.writes())


class TestFeishuTasks(TodoContract):
    """待办过契约。"""

    async def make_todos(self) -> TodoHarness:
        """造 harness。"""
        return _TodoHarness()


class _ContactHarness:
    """通讯录 harness。"""

    def __init__(self) -> None:
        """造环境与通讯录。"""
        self.env = _Env()
        self.source: ContactSource = FeishuContacts(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, name: str, email: str) -> Contact:
        """直接放进假飞书。"""
        item = self.env.fake.put_person(ACCOUNTS[scope.owner_id][1], name, email)
        return contact_from_feishu(item, source_id="feishu.contact")


class TestFeishuContacts(ContactContract):
    """通讯录过契约。"""

    async def make_contacts(self) -> ContactHarness:
        """造 harness。"""
        return _ContactHarness()


class _MailHarness:
    """邮件 harness。"""

    def __init__(self) -> None:
        """造环境与邮箱。"""
        self.env = _Env()
        self.source: MailReader | DocReader = FeishuMail(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str, body: str) -> str:
        """直接放进假飞书。"""
        return self.env.fake.put_mail(ACCOUNTS[scope.owner_id][1], subject=title, body=body)


class TestFeishuMail(ReaderContract):
    """邮箱过契约。"""

    async def make_reader(self) -> ReaderHarness:
        """造 harness。"""
        return _MailHarness()


class _DocHarness:
    """云文档 harness。"""

    def __init__(self) -> None:
        """造环境与云文档。"""
        self.env = _Env()
        self.source: MailReader | DocReader = FeishuDocs(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, title: str, body: str) -> str:
        """直接放进假飞书。"""
        return self.env.fake.put_doc(ACCOUNTS[scope.owner_id][1], title=title, body=body)


class TestFeishuDocs(ReaderContract):
    """云文档过契约。"""

    async def make_reader(self) -> ReaderHarness:
        """造 harness。"""
        return _DocHarness()


class _MessageHarness:
    """消息 harness。"""

    def __init__(self) -> None:
        """造环境与消息。"""
        self.env = _Env()
        self.source: MessageReader = FeishuMessages(*self.env.args(), clock=_clock)

    async def seed(self, scope: Scope, *, text: str, at: datetime) -> str:
        """直接放进假飞书。"""
        return self.env.fake.put_message(ACCOUNTS[scope.owner_id][1], text=text, at=at)


class TestFeishuMessages(MessageContract):
    """消息过契约。"""

    async def make_messages(self) -> MessageHarness:
        """造 harness。"""
        return _MessageHarness()


class _SelfHarness:
    """发给自己 harness。"""

    def __init__(self) -> None:
        """造环境与发送器。"""
        self.env = _Env()
        self.source: SelfMessenger = FeishuSelfMessenger(*self.env.args(), _app, clock=_clock)

    def delivered(self) -> list[tuple[str, str]]:
        """已送达的（收件人，文本）；把 open_id 换成作用域里的主人 id 以对上契约。"""
        names = {v[1]: k for k, v in ACCOUNTS.items()}
        return [(names[to], text) for to, text in self.env.fake.messages_sent]


class TestFeishuSelfMessenger(SelfMessengerContract):
    """发给自己过契约。"""

    async def make_messenger(self) -> SelfMessengerHarness:
        """造 harness。"""
        return _SelfHarness()


# ---- 飞书特有的行为 ----


async def test_feishu_nonzero_code_is_error() -> None:
    """200 + 非零 code：读抛 ``SourceUnavailable``、写抛 ``SourceWriteFailed``，不当成功。"""
    h = _CalHarness()
    h.env.fake.fail_once("GET", "/events", {"code": 1254000, "msg": "bad"})
    with pytest.raises(SourceUnavailable) as read:
        await h.source.list_events(A, start=T0, end=T0 + HOUR)
    assert not read.value.retryable
    h.env.fake.fail_once("POST", "/events", {"code": 1254000, "msg": "bad"})
    with pytest.raises(SourceWriteFailed) as write:
        await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    assert not write.value.retryable
    assert not is_uncertain(write.value)
    h.env.fake.fail_once("GET", "/events", {"code": 99991400, "msg": "slow down"})
    with pytest.raises(SourceUnavailable) as limited:
        await h.source.list_events(A, start=T0, end=T0 + HOUR)
    assert limited.value.retryable


async def test_token_code_refreshes_once_then_reauth() -> None:
    """200 + 99991663 / 99991677：换授权重试一次；仍被拒要重新授权。"""
    h = _CalHarness()
    h.env.fake.expire("token-a")
    await h.source.list_events(A, start=T0, end=T0 + HOUR)
    assert h.env.grants.refreshes == 1
    h2 = _CalHarness()
    h2.env.fake.expire("token-a")
    h2.env.fake.expire("token-a-r1")
    with pytest.raises(ReauthRequired):
        await h2.source.list_events(A, start=T0, end=T0 + HOUR)
    h3 = _CalHarness()
    h3.env.fake.tokens.pop("token-a")  # 令牌无效：99991663
    await h3.source.list_events(A, start=T0, end=T0 + HOUR)
    assert h3.env.grants.refreshes == 1


def _resp(status: int, body: object) -> httpx.Response:
    """造一个响应。"""
    return httpx.Response(status, json=body)


def test_check_feishu_classifies() -> None:
    """``check_feishu``：HTTP 先于 code；400 带令牌类 code 也算令牌被拒；格式不对读写各自报。"""
    assert check_feishu(_resp(200, {"code": 0, "data": {"a": 1}}), write=False)["data"] == {"a": 1}
    with pytest.raises(TokenRejected):
        check_feishu(_resp(400, {"code": 99991677}), write=False)
    with pytest.raises(TokenRejected):
        check_feishu(_resp(200, {"code": 99991668}), write=True)
    with pytest.raises(NotFoundError):
        check_feishu(_resp(404, {"code": 1}), write=False)
    with pytest.raises(SourceUnavailable):
        check_feishu(httpx.Response(200, text="<html>"), write=False)
    with pytest.raises(SourceWriteFailed) as unreadable:
        check_feishu(httpx.Response(200, text="<html>"), write=True)
    assert is_uncertain(unreadable.value)


async def test_all_day_and_case_insensitive_owner() -> None:
    """全天日程带时区、``all_day=True``；参与人邮箱大小写不同仍认出是主人，可以改。"""
    h = _CalHarness()
    item = h.env.fake.put_event(
        "ou_a", title="休假", start=datetime(2026, 12, 2, tzinfo=UTC),
        end=datetime(2026, 12, 3, tzinfo=UTC), all_day=True, attendees=("ou_a",))
    events = await h.source.list_events(A, start=datetime(2026, 12, 1, tzinfo=UTC),
                                        end=datetime(2026, 12, 5, tzinfo=UTC))
    assert len(events) == 1
    got = events[0]
    assert got.all_day
    assert got.start == datetime(2026, 12, 2, tzinfo=UTC)
    assert got.start.tzinfo is not None
    assert got.attendees == ("ou_a",)
    assert got.organizer_is_owner
    moved = await h.source.update_event(A, item["event_id"], EventPatch(title="长假"))
    assert moved.title == "长假"
    created = await h.source.create_event(A, EventDraft("写周报", T0, T0 + HOUR,
                                                        attendees=("A@x.COM", "OU_A")))
    assert created.external_id


async def test_event_requests_shape() -> None:
    """建：不带参与人、``attendee_ability=none``、按 busy 写 free_busy；改与删带 ``need_notification=false``。"""
    h = _CalHarness()
    created = await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR, busy=False,
                                                        attendees=("ou_a",)))
    await h.source.update_event(A, created.external_id, EventPatch(title="改"))
    await h.source.delete_event(A, created.external_id)
    writes = [r for r in h.env.fake.requests if r.method in ("POST", "PATCH", "DELETE")
              and "/events" in r.url.path]
    assert [r.method for r in writes] == ["POST", "PATCH", "DELETE"]
    body = json.loads(writes[0].content)
    assert "attendees" not in body
    assert body["attendee_ability"] == "none"
    assert body["free_busy_status"] == "free"
    assert body["start_time"]["timestamp"] == str(int(T0.timestamp()))
    assert all(r.url.params.get("need_notification") == "false" for r in writes[1:])
    assert created.busy is False


async def test_patch_adding_non_owner_attendee_refused_no_write() -> None:
    """改自己的日程时补丁想加别人：被拒，对方一次写请求都没有。"""
    h = _CalHarness()
    created = await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    before = h.write_calls()
    with pytest.raises(OutwardNotAllowed):
        await h.source.update_event(A, created.external_id,
                                    EventPatch(attendees=("ou_a", "ou_wang")))
    assert h.write_calls() == before


async def test_write_5xx_and_timeout_are_uncertain_without_retry() -> None:
    """写遇 5xx 或超时：结果不明，不自动重发，只有一次写请求到对方。"""
    h = _CalHarness()
    h.env.fake.fail_once("POST", "/events", 500)
    with pytest.raises(SourceWriteFailed) as info:
        await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    assert is_uncertain(info.value)
    assert len(h.env.fake.writes()) == 1
    created = await h.source.create_event(A, EventDraft("会2", T0, T0 + HOUR))
    h.env.fake.fail_once("DELETE", "/events/", httpx.ReadTimeout("slow"))
    before = len(h.env.fake.writes())
    with pytest.raises(SourceWriteFailed) as info2:
        await h.source.delete_event(A, created.external_id)
    assert is_uncertain(info2.value)
    assert len(h.env.fake.writes()) == before + 1


async def test_read_5xx_is_retryable_unavailable() -> None:
    """读遇 5xx 是可重试的读失败。"""
    h = _CalHarness()
    h.env.fake.fail_once("GET", "/events", 503)
    with pytest.raises(SourceUnavailable) as info:
        await h.source.list_events(A, start=T0, end=T0 + HOUR)
    assert info.value.retryable


async def test_list_follows_pages_and_single_grant() -> None:
    """日程与待办跟着 ``page_token`` 翻完；一次操作只取一次授权。"""
    h = _CalHarness()
    h.env.fake.page_size = 2
    for n in range(5):
        await h.seed(A, title=f"e{n}", start=T0 + n * HOUR, end=T0 + (n + 1) * HOUR)
    calls = 0
    inner = h.env.grants

    async def counting(scope: Scope, *, refresh: bool = False) -> Grant:
        """数取授权的次数。"""
        nonlocal calls
        calls += 1
        return await inner(scope, refresh=refresh)

    src = FeishuCalendar(h.env.http, counting, clock=_clock)
    events = await src.list_events(A, start=T0 - HOUR, end=T0 + 10 * HOUR)
    assert [e.title for e in events] == ["e0", "e1", "e2", "e3", "e4"]
    assert calls == 1


async def test_page_cap_raises_not_truncates() -> None:
    """翻页超过上限：报 ``SourceUnavailable``，不悄悄截断。"""
    h = _TodoHarness()
    h.env.fake.page_size = 1
    for n in range(25):
        h.env.fake.put_task("ou_a", f"t{n}")
    with pytest.raises(SourceUnavailable, match="页"):
        await h.source.list_todos(A, include_done=True)


async def test_contacts_and_mail_stop_at_limit() -> None:
    """通讯录、邮箱分页取到 limit 为止。"""
    c = _ContactHarness()
    c.env.fake.page_size = 2
    for n in range(5):
        c.env.fake.put_person("ou_a", f"人{n}", f"p{n}@x.com")
    assert len(await c.source.list_contacts(A, limit=4)) == 4
    assert len(await c.source.list_contacts(A, limit=100)) == 5
    assert len(await c.source.list_contacts(A, query="人", limit=3)) == 3
    m = _MailHarness()
    m.env.fake.page_size = 2
    for n in range(5):
        m.env.fake.put_mail("ou_a", subject=f"信{n}", body="正文")
    assert len(await m.source.search(A, "信", limit=3)) == 3


async def test_task_create_members_only_owner() -> None:
    """新建任务的请求体里 ``members`` 只有主人（assignee），没有关注人；改与完成走 update_fields。"""
    h = _TodoHarness()
    created = await h.source.create_todo(A, TodoDraft("交报告", due=T0))
    req = next(r for r in h.env.fake.requests if r.method == "POST")
    body = json.loads(req.content)
    assert body["members"] == [{"id": "ou_a", "type": "user", "role": "assignee"}]
    assert created.assigned_to_owner_only
    assert created.due == T0
    assert body["due"]["timestamp"] == str(int(T0.timestamp() * 1000))
    renamed = await h.source.update_todo(A, created.external_id, TodoPatch(title="交年报"))
    assert renamed.title == "交年报"
    patch = next(r for r in h.env.fake.requests if r.method == "PATCH")
    assert json.loads(patch.content) == {"task": {"summary": "交年报"},
                                         "update_fields": ["summary"]}
    done = await h.source.complete_todo(A, created.external_id)
    assert done.done
    shared = await h.seed(A, title="团队", assigned_to_owner_only=False)
    assert not shared.assigned_to_owner_only
    with pytest.raises(OutwardNotAllowed):
        await h.source.update_todo(A, shared.external_id, TodoPatch(title="x"))
    with pytest.raises(OutwardNotAllowed):
        await h.source.update_todo(A, created.external_id,
                                   TodoPatch(assigned_to_owner_only=False))
    assert B.owner_id == "own_b"


async def test_mail_summary_clips_long_body() -> None:
    """5,000 字正文：摘要里正文部分不超过 300 字，且不含全文。"""
    h = _MailHarness()
    body = "很长的正文" * 1000
    mid = h.env.fake.put_mail("ou_a", subject="年报", body=body)
    got = await h.source.get_summary(A, mid)
    assert "年报" in got.summary
    assert got.summary.startswith("Wang <wang@x.com>")
    body_part = got.summary.split(" · ")[-1]
    assert 0 < len(body_part) <= 300
    assert len(got.summary) < 600
    assert body not in got.summary
    assert got.fetched_at == NOW
    assert got.label == EXTERNAL_LABEL


async def test_docs_summary_and_search_cap() -> None:
    """云文档：外部 id 是 ``类型:token``；元信息摘要含标题、所有者、修改时间；搜索按偏移翻页。"""
    h = _DocHarness()
    ext = h.env.fake.put_doc("ou_a", title="复盘", body="x")
    got = await h.source.get_summary(A, ext)
    assert got.external_id == ext
    assert "复盘" in got.summary
    assert "ou_a" in got.summary
    assert "2026-11-30" in got.summary
    assert got.ref.startswith("https://")
    for n in range(120):
        h.env.fake.put_doc("ou_a", title=f"报告{n}", body="y")
    assert len(await h.source.search(A, "报告", limit=100)) == 100
    h.env.fake.page_size = 1
    h.env.fake.put_doc("ou_a", title="报告尾", body="z")
    with pytest.raises(SourceUnavailable, match="页"):
        await h.source.search(A, "报告", limit=500)
    with pytest.raises(NotFoundError):
        await h.source.get_summary(A, "not a doc id")


async def test_message_text_clipped_and_types() -> None:
    """文本消息前 200 字；非文本写类型名；摘要含会话名；get_summary 同样。"""
    h = _MessageHarness()
    long_id = h.env.fake.put_message("ou_a", text="话" * 1000, at=T0 + HOUR)
    img_id = h.env.fake.put_message("ou_a", text="", at=T0 + 2 * HOUR, msg_type="image")
    got = await h.source.list_recent(A, since=T0)
    by_id = {o.external_id: o for o in got}
    assert "项目群" in by_id[long_id].summary
    assert len(by_id[long_id].summary.split(" · ")[-1]) <= 201
    assert by_id[img_id].summary.endswith("[图片]")
    single = await h.source.get_summary(A, long_id)
    assert single.summary == by_id[long_id].summary
    with pytest.raises(NotFoundError):
        await h.source.get_summary(A, "nope")


async def test_messages_merge_chats_newest_first_limit() -> None:
    """多个会话的消息合并后最新在前，截到 limit。"""
    h = _MessageHarness()
    h.env.fake.put_message("ou_a", text="甲1", at=T0 + HOUR, chat="oc_1")
    h.env.fake.put_message("ou_a", text="乙1", at=T0 + 2 * HOUR, chat="oc_2")
    h.env.fake.put_message("ou_a", text="甲2", at=T0 + 3 * HOUR, chat="oc_1")
    got = await h.source.list_recent(A, since=T0, limit=2)
    assert [o.summary.split(" · ")[-1] for o in got] == ["甲2", "乙1"]


async def test_self_message_fetches_tenant_token_each_time() -> None:
    """发给自己：每次现取应用令牌；收件人是 ``owner_ids[0]``；空文本报错；应用凭据不对则失败。"""
    h = _SelfHarness()
    mid = await h.source.send_to_self(A, "提醒")
    await h.source.send_to_self(B, "另一位")
    assert mid
    assert h.env.fake.messages_sent == [("ou_a", "提醒"), ("ou_b", "另一位")]
    tenant_calls = [c for c in h.env.fake.calls if "tenant_access_token" in c[1]]
    assert len(tenant_calls) == 2
    with pytest.raises(ValueError, match="空"):
        await h.source.send_to_self(A, "  ")
    h.env.fake.app = ("other", "x")
    with pytest.raises(SourceUnavailable):
        await h.source.send_to_self(A, "hi")
    assert len(h.env.fake.messages_sent) == 2


async def test_self_message_write_failure_is_uncertain_on_5xx() -> None:
    """发消息遇 5xx：结果不明，只发了一次。"""
    h = _SelfHarness()
    h.env.fake.fail_once("POST", "/im/v1/messages", 502)
    with pytest.raises(SourceWriteFailed) as info:
        await h.source.send_to_self(A, "hi")
    assert is_uncertain(info.value)
    assert [c for c in h.env.fake.calls if c == ("POST", "/open-apis/im/v1/messages")] == [
        ("POST", "/open-apis/im/v1/messages")]


async def test_get_contact_rejects_malformed_id_without_request() -> None:
    """不是 open_id 形状的 id：不发请求，返回 None。"""
    h = _ContactHarness()
    assert await h.source.get_contact(A, "../etc") is None
    assert h.env.fake.calls == []


async def test_calendar_create_idempotency_key_notes_timezone_and_get() -> None:
    """飞书日历：client_id 进查询串 idempotency_key（sha256，64 位）；notes 进 description；timezone 进两端；get_event 取回。"""
    h = _CalHarness()
    draft = EventDraft("会", T0, T0 + HOUR, attendees=("ou_a",), client_id="cli-7",
                       notes="议程：预算", timezone="Asia/Shanghai")
    created = await h.source.create_event(A, draft)
    post = next(r for r in h.env.fake.requests if r.method == "POST" and "/events" in r.url.path)
    body = json.loads(post.content)
    assert post.url.params["idempotency_key"] == hashlib.sha256(b"cli-7").hexdigest()
    assert body["description"] == "议程：预算"
    assert body["start_time"]["timezone"] == "Asia/Shanghai"
    assert body["end_time"]["timezone"] == "Asia/Shanghai"
    got = await h.source.get_event(A, created.external_id)
    assert got is not None and got.external_id == created.external_id
    h.env.fake.box("ou_a").events[created.external_id]["status"] = "cancelled"
    assert await h.source.get_event(A, created.external_id) is None
    assert await h.source.get_event(A, "nope") is None
    with pytest.raises(ValueError, match="时区"):
        EventDraft("会", T0, T0 + HOUR, timezone="Mars/Olympus")


async def test_task_create_client_token_and_description() -> None:
    """飞书任务：client_id 进请求体 client_token（sha256，64 位）；notes 进 description（建与改）。"""
    h = _TodoHarness()
    created = await h.source.create_todo(A, TodoDraft("交报告", client_id="cli-3", notes="含附录"))
    await h.source.update_todo(A, created.external_id, TodoPatch(notes="改了"))
    post = next(r for r in h.env.fake.requests if r.method == "POST")
    patch = next(r for r in h.env.fake.requests if r.method == "PATCH")
    body = json.loads(post.content)
    assert body["client_token"] == hashlib.sha256(b"cli-3").hexdigest()
    assert body["description"] == "含附录"
    assert json.loads(patch.content) == {"task": {"description": "改了"},
                                         "update_fields": ["description"]}
    assert FeishuTasks.dedupes_client_id is True


async def test_get_event_attendees_404_is_none() -> None:
    """读日程之后读参与人时 404（间隙里被删）：返回 None。"""
    h = _CalHarness()
    created = await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    h.env.fake.fail_once("GET", "/attendees", 404)
    assert await h.source.get_event(A, created.external_id) is None


async def test_malformed_2xx_write_is_uncertain() -> None:
    """写回了 ``code=0`` 却缺 ``event``/``task``：按结果不明报，不重发。"""
    h = _CalHarness()
    h.env.fake.fail_once("POST", "/events", {"code": 0, "data": {}})
    with pytest.raises(SourceWriteFailed) as info:
        await h.source.create_event(A, EventDraft("会", T0, T0 + HOUR))
    assert is_uncertain(info.value)
    assert len(h.env.fake.writes()) == 1
    t = _TodoHarness()
    t.env.fake.fail_once("POST", "/tasks", {"code": 0, "data": {"task": "oops"}})
    with pytest.raises(SourceWriteFailed) as todo:
        await t.source.create_todo(A, TodoDraft("买菜"))
    assert is_uncertain(todo.value)


async def test_patch_times_keeps_all_day_and_zone() -> None:
    """只改时间：全天的还是全天，定时的沿用原来的时区（不悄悄变成 UTC）；只给时区不给时间就拒。"""
    h = _CalHarness()
    holiday = h.env.fake.put_event("ou_a", title="休假", start=T0, end=T0 + HOUR, all_day=True)
    await h.source.update_event(A, holiday["event_id"], EventPatch(
        start=T0 + 48 * HOUR, end=T0 + 72 * HOUR))
    patches = [r for r in h.env.fake.requests if r.method == "PATCH"]
    assert "date" in json.loads(patches[-1].content)["start_time"]
    meeting = h.env.fake.put_event("ou_a", title="会", start=T0, end=T0 + HOUR)
    meeting["start_time"]["timezone"] = "Asia/Shanghai"
    await h.source.update_event(A, meeting["event_id"], EventPatch(start=T0, end=T0 + HOUR))
    patches = [r for r in h.env.fake.requests if r.method == "PATCH"]
    assert json.loads(patches[-1].content)["start_time"]["timezone"] == "Asia/Shanghai"
    before = len(h.env.fake.writes())
    with pytest.raises(ValueError):
        await h.source.update_event(A, meeting["event_id"], EventPatch(timezone="Asia/Tokyo"))
    assert len(h.env.fake.writes()) == before
