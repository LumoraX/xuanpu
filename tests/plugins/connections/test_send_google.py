"""Google 的发送插件（N1 稿第 5.6 节，验收 #17）：Gmail ``raw`` 的 ``Message-ID`` 由键导出、
邀请带 ``sendUpdates=all`` 与 ``id=sha256(键)``、回复只改 ``self`` 那一项；拒绝与结果不明分开。"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email import message_from_bytes, policy
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from plugins.connections._common.errors import UncertainWriteFailed
from plugins.connections._common.grants import Grant
from plugins.connections._common.http import make_client
from plugins.connections.google.client import GOOGLE_HOSTS
from plugins.connections.google.invites import GoogleInvites
from plugins.connections.google.mail_send import GoogleMailSender
from server.kernel.connectors.outbound import (
    Invitation,
    InviteResponse,
    OutboundMail,
    Recipient,
    SendRejected,
)
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.scope import Scope

A = scope_for("own_a")
NOW = datetime(2026, 12, 4, 9, tzinfo=UTC)
KEY = "outbound.send_mail:dec_1"
ZHANG = Recipient("google.contact:people/1", "老张", "zhang@example.com")
Handler = Callable[[httpx.Request], httpx.Response]


async def _grants(scope: Scope, *, refresh: bool = False) -> Grant:
    """固定的一份授权。"""
    return Grant(connection_id="con_g", access_token="user-token", owner_ids=("me@x.com",),
                 account="me@x.com")


class Recorder:
    """记下全部请求，按给的处理函数回答。"""

    def __init__(self, handler: Handler) -> None:
        """记下处理函数。"""
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """记一次再回答。"""
        self.requests.append(request)
        return self.handler(request)

    def client(self) -> httpx.AsyncClient:
        """带出口白名单、走本记录器的客户端。"""
        return make_client(GOOGLE_HOSTS, timeout=5, transport=httpx.MockTransport(self))

    def body(self, i: int) -> dict[str, Any]:
        """第 ``i`` 个请求的 JSON 体。"""
        data: dict[str, Any] = json.loads(self.requests[i].content)
        return data


def _mail(**kw: Any) -> OutboundMail:
    """一封给老张的邮件。"""
    values: dict[str, Any] = {"to": (ZHANG,), "subject": "周四的会", "body": "老张，周四见。",
                              "signature": "（某某的管家代发）", "label": OWNER_LABEL}
    values.update(kw)
    return OutboundMail(**values)


def _raw(rec: Recorder, i: int) -> Any:
    """第 ``i`` 个请求里 ``raw`` 解开的邮件。"""
    raw = rec.body(i)["raw"]
    return message_from_bytes(base64.urlsafe_b64decode(raw), policy=policy.default)


async def test_gmail_raw_message_id_from_key() -> None:
    """验收 #17：Gmail ``raw`` 的 ``Message-ID`` 由键导出；收件人、主题、署名空一行接在正文后。"""
    rec = Recorder(lambda r: httpx.Response(200, json={"id": "m1", "threadId": "t1"}))
    async with rec.client() as http:
        receipt = await GoogleMailSender(http, _grants, clock=lambda: NOW).send(
            A, _mail(), idempotency_key=KEY)
    [req] = rec.requests
    assert (req.method, req.url.path) == ("POST", "/gmail/v1/users/me/messages/send")
    assert req.headers["Authorization"] == "Bearer user-token"
    msg = _raw(rec, 0)
    digest = hashlib.sha256(KEY.encode()).hexdigest()
    assert msg["Message-ID"] == f"<{digest[:32]}@xuanpu>"
    assert msg["To"].addresses[0].addr_spec == "zhang@example.com"
    assert msg["Subject"] == "周四的会"
    assert msg.get_content() == "老张，周四见。\n\n（某某的管家代发）\n"
    assert "threadId" not in rec.body(0)
    assert (receipt.channel_id, receipt.external_id, receipt.sent_at) == (
        "google.mail_send", "m1", NOW)


async def test_gmail_reply_threads() -> None:
    """回复：先读原邮件，带 ``In-Reply-To``、``References`` 与 ``threadId``。"""

    def handle(request: httpx.Request) -> httpx.Response:
        """读原邮件回头部，发送回 id。"""
        if request.method == "GET":
            return httpx.Response(200, json={"id": "orig", "threadId": "t9", "payload": {
                "headers": [{"name": "Message-ID", "value": "<orig@mail>"},
                            {"name": "References", "value": "<root@mail>"}]}})
        return httpx.Response(200, json={"id": "m2"})

    rec = Recorder(handle)
    async with rec.client() as http:
        await GoogleMailSender(http, _grants, clock=lambda: NOW).send(
            A, _mail(in_reply_to="orig"), idempotency_key=KEY)
    assert [r.method for r in rec.requests] == ["GET", "POST"]
    msg = _raw(rec, 1)
    assert msg["In-Reply-To"] == "<orig@mail>"
    assert msg["References"] == "<root@mail> <orig@mail>"
    assert rec.body(1)["threadId"] == "t9"


@pytest.mark.parametrize(("status", "code", "retryable"), [
    (403, "forbidden", False), (400, "http_400", False), (429, "rate_limited", True)])
async def test_gmail_rejections(status: int, code: str, retryable: bool) -> None:
    """对方明确拒绝：``SendRejected``，原因在 ``reject_code``。"""
    rec = Recorder(lambda r: httpx.Response(status, json={"error": {}}))
    async with rec.client() as http:
        with pytest.raises(SendRejected) as caught:
            await GoogleMailSender(http, _grants, clock=lambda: NOW).send(
                A, _mail(), idempotency_key=KEY)
    assert (caught.value.reject_code, caught.value.retryable) == (code, retryable)


@pytest.mark.parametrize("answer", [httpx.Response(503), httpx.ReadTimeout("slow")])
async def test_gmail_uncertain_passes_through(answer: httpx.Response | Exception) -> None:
    """5xx 与超时：结果不明，原样上抛（不是 ``SendRejected``），只发了一次。"""

    def handle(request: httpx.Request) -> httpx.Response:
        """回 5xx 或超时。"""
        if isinstance(answer, Exception):
            raise answer
        return answer

    rec = Recorder(handle)
    async with rec.client() as http:
        with pytest.raises(UncertainWriteFailed):
            await GoogleMailSender(http, _grants, clock=lambda: NOW).send(
                A, _mail(), idempotency_key=KEY)
    assert len(rec.requests) == 1


def _invitation() -> Invitation:
    """周四一小时的会，邀老张。"""
    start = datetime(2026, 12, 10, 2, tzinfo=UTC)
    return Invitation(title="周会", start=start, end=start + timedelta(hours=1),
                      attendees=(ZHANG,), signature="（某某的管家代发）", label=OWNER_LABEL,
                      notes="带上周报")


async def test_invite_send_updates_all_and_id_from_key() -> None:
    """验收 #17：邀请带 ``sendUpdates=all`` 与 ``id=sha256(键)``；署名写进说明末尾；409 视为已发。"""
    digest = hashlib.sha256(KEY.encode()).hexdigest()
    answers = iter([httpx.Response(200, json={"id": digest, "htmlLink": "https://cal/1"}),
                    httpx.Response(409, json={}),
                    httpx.Response(200, json={"id": digest, "htmlLink": "https://cal/1"})])
    rec = Recorder(lambda r: next(answers))
    async with rec.client() as http:
        invites = GoogleInvites(http, _grants, clock=lambda: NOW)
        first = await invites.send(A, _invitation(), idempotency_key=KEY)
        again = await invites.send(A, _invitation(), idempotency_key=KEY)
    post = rec.requests[0]
    assert (post.method, post.url.path) == ("POST", "/calendar/v3/calendars/primary/events")
    assert post.url.params["sendUpdates"] == "all"
    body = rec.body(0)
    assert body["id"] == digest
    assert body["attendees"] == [{"email": "zhang@example.com", "displayName": "老张"}]
    assert body["description"] == "带上周报\n\n（某某的管家代发）"
    assert [r.method for r in rec.requests] == ["POST", "POST", "GET"]
    assert (first.external_id, first.ref) == (again.external_id, again.ref) == (digest,
                                                                                 "https://cal/1")


async def test_invite_respond_changes_only_self() -> None:
    """验收 #17：回复读回参与人，只改 ``self: true`` 那一项的 ``responseStatus`` 与 ``comment``。"""
    others = [{"email": "zhou@example.com", "organizer": True, "responseStatus": "accepted"},
              {"email": "li@example.com", "responseStatus": "needsAction"}]
    me = {"email": "me@x.com", "self": True, "responseStatus": "needsAction"}

    def handle(request: httpx.Request) -> httpx.Response:
        """读回原日程，写回成功。"""
        if request.method == "GET":
            return httpx.Response(200, json={"id": "ev1", "attendees": [*others, me]})
        return httpx.Response(200, json={"id": "ev1", "htmlLink": "https://cal/ev1"})

    rec = Recorder(handle)
    async with rec.client() as http:
        await GoogleInvites(http, _grants, clock=lambda: NOW).respond(
            A, InviteResponse("google.calendar", "ev1", "accepted", OWNER_LABEL, note="准时到"),
            idempotency_key=KEY)
    patch = rec.requests[1]
    assert (patch.method, patch.url.path) == ("PATCH", "/calendar/v3/calendars/primary/events/ev1")
    assert patch.url.params["sendUpdates"] == "all"
    assert rec.body(1) == {"attendees": [*others, {**me, "responseStatus": "accepted",
                                                   "comment": "准时到"}]}


async def test_invite_respond_not_invited_and_cancel() -> None:
    """主人不在参与人里：``SendRejected``、不写；撤回带 ``sendUpdates=all``，已删（410）算撤回过。"""
    answers = iter([httpx.Response(200, json={"id": "ev1", "attendees": []}),
                    httpx.Response(204), httpx.Response(410)])
    rec = Recorder(lambda r: next(answers))
    async with rec.client() as http:
        invites = GoogleInvites(http, _grants, clock=lambda: NOW)
        with pytest.raises(SendRejected, match="not_invited"):
            await invites.respond(A, InviteResponse("google.calendar", "ev1", "declined",
                                                    OWNER_LABEL), idempotency_key=KEY)
        await invites.cancel(A, "ev1", idempotency_key=KEY)
        await invites.cancel(A, "ev1", idempotency_key=KEY)
    assert [r.method for r in rec.requests] == ["GET", "DELETE", "DELETE"]
    assert rec.requests[1].url.params["sendUpdates"] == "all"
