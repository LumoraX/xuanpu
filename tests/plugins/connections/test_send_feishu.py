"""飞书的发送插件（N1 稿第 5.6 节，验收 #16 后段、#17）：消息带 ``uuid`` 且长 32、用用户令牌；
邮件走 ``…/user_mailboxes/me/messages/send``；邀请建事件再加参与人；回复体是 ``{"rsvp_status": "accept"}``。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from plugins.connections._common.errors import UncertainWriteFailed
from plugins.connections._common.grants import Grant
from plugins.connections._common.http import make_client
from plugins.connections.feishu.client import FEISHU_HOSTS
from plugins.connections.feishu.invites import FeishuInvites
from plugins.connections.feishu.send import FeishuMailSender, FeishuMessageSender
from server.kernel.connectors.outbound import (
    Invitation,
    InviteResponse,
    OutboundMail,
    OutboundMessage,
    Recipient,
    SendRejected,
)
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.scope import Scope

A = scope_for("own_a")
NOW = datetime(2026, 12, 4, 9, tzinfo=UTC)
KEY = "outbound.send_message:dec_1"
DIGEST = hashlib.sha256(KEY.encode()).hexdigest()
ZHANG = Recipient("feishu.contact:ou_zhang", "老张", "ou_zhang")
Handler = Callable[[httpx.Request], httpx.Response]


async def _grants(scope: Scope, *, refresh: bool = False) -> Grant:
    """固定的一份用户授权。"""
    return Grant(connection_id="con_f", access_token="user-token", owner_ids=("ou_me",),
                 account="me@corp.com")


def ok(data: dict[str, Any] | None = None) -> httpx.Response:
    """飞书的成功响应。"""
    return httpx.Response(200, json={"code": 0, "msg": "success", "data": data or {}})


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
        return make_client(FEISHU_HOSTS, timeout=5, transport=httpx.MockTransport(self))

    def body(self, i: int) -> dict[str, Any]:
        """第 ``i`` 个请求的 JSON 体。"""
        data: dict[str, Any] = json.loads(self.requests[i].content)
        return data


def _message(to: Recipient = ZHANG) -> OutboundMessage:
    """一条给老张的消息。"""
    return OutboundMessage(to=to, text="老张，我晚十分钟到。", signature="（某某的管家代发）",
                           label=OWNER_LABEL)


async def test_message_uuid_and_user_token() -> None:
    """验收 #17：消息带 ``uuid`` 且长 32（幂等键 sha256 前 32 位）、用用户令牌；署名另起一行。"""
    rec = Recorder(lambda r: ok({"message_id": "om_1"}))
    async with rec.client() as http:
        receipt = await FeishuMessageSender(http, _grants, clock=lambda: NOW).send(
            A, _message(), idempotency_key=KEY)
    [req] = rec.requests
    assert (req.method, req.url.path) == ("POST", "/open-apis/im/v1/messages")
    assert req.url.params["receive_id_type"] == "open_id"
    assert req.headers["Authorization"] == "Bearer user-token"
    body = rec.body(0)
    assert len(body["uuid"]) == 32 and body["uuid"] == DIGEST[:32]
    assert (body["receive_id"], body["msg_type"]) == ("ou_zhang", "text")
    assert json.loads(body["content"]) == {"text": "老张，我晚十分钟到。\n（某某的管家代发）"}
    assert (receipt.channel_id, receipt.external_id) == ("feishu.message_send", "om_1")


async def test_message_rejections_and_uncertain() -> None:
    """权限不足（400 / 230027）是 ``SendRejected``；5xx 结果不明原样上抛；不是飞书用户不发。"""
    answers = iter([httpx.Response(400, json={"code": 230027, "msg": "no permission"}),
                    httpx.Response(502, text="bad gateway")])
    rec = Recorder(lambda r: next(answers))
    async with rec.client() as http:
        sender = FeishuMessageSender(http, _grants, clock=lambda: NOW)
        with pytest.raises(SendRejected) as caught:
            await sender.send(A, _message(), idempotency_key=KEY)
        assert (caught.value.reject_code, caught.value.retryable) == ("platform_230027", False)
        with pytest.raises(UncertainWriteFailed):
            await sender.send(A, _message(), idempotency_key=KEY)
        with pytest.raises(SendRejected, match="not_feishu_user"):
            await sender.send(A, _message(Recipient("ent_1", "老张", "zhang@example.com")),
                              idempotency_key=KEY)
    assert len(rec.requests) == 2


def _mail() -> OutboundMail:
    """一封给老张（邮箱）的邮件，抄送老李。"""
    return OutboundMail(to=(Recipient("ent_1", "老张", "zhang@example.com"),),
                        cc=(Recipient("ent_2", "老李", "li@example.com"),), subject="周四的会",
                        body="老张，周四见。", signature="（某某的管家代发）", label=OWNER_LABEL)


async def test_mail_send_path_and_body() -> None:
    """验收 #16 后段：飞书发邮件走 ``…/user_mailboxes/me/messages/send``；纯文本正文、姓名与地址、dedupe_key。"""
    rec = Recorder(lambda r: ok({"message_id": "mail_1"}))
    async with rec.client() as http:
        receipt = await FeishuMailSender(http, _grants, clock=lambda: NOW).send(
            A, _mail(), idempotency_key=KEY)
    [req] = rec.requests
    assert (req.method, req.url.path) == (
        "POST", "/open-apis/mail/v1/user_mailboxes/me/messages/send")
    assert rec.body(0) == {
        "subject": "周四的会", "to": [{"mail_address": "zhang@example.com", "name": "老张"}],
        "cc": [{"mail_address": "li@example.com", "name": "老李"}],
        "body_plain_text": "老张，周四见。\n\n（某某的管家代发）", "dedupe_key": DIGEST[:32]}
    assert (receipt.channel_id, receipt.external_id) == ("feishu.mail_send", "mail_1")


async def test_mail_duplicate_is_sent_and_quota_is_rejected() -> None:
    """重复（409 / 1236005）视为上一次已发、交回回执；超限（429 / 1236007）是 ``SendRejected``。"""
    answers = iter([httpx.Response(409, json={"code": 1236005, "msg": "duplicate"}),
                    httpx.Response(429, json={"code": 1236007, "msg": "quota"})])
    rec = Recorder(lambda r: next(answers))
    async with rec.client() as http:
        sender = FeishuMailSender(http, _grants, clock=lambda: NOW)
        dup = await sender.send(A, _mail(), idempotency_key=KEY)
        assert dup.external_id == f"dedupe:{DIGEST[:32]}"
        with pytest.raises(SendRejected) as caught:
            await sender.send(A, _mail(), idempotency_key=KEY)
    assert caught.value.reject_code == "platform_1236007"


def _primary(request: httpx.Request) -> httpx.Response | None:
    """主日历请求的回答；不是就 None。"""
    if request.url.path.endswith("/calendars/primary"):
        return ok({"calendars": [{"calendar": {"calendar_id": "cal_me"}}]})
    return None


async def test_invite_send_creates_event_then_attendees() -> None:
    """邀请：建事件带 ``idempotency_key=sha256(键)``，再加参与人且 ``need_notification`` 为真。"""

    def handle(request: httpx.Request) -> httpx.Response:
        """主日历、建事件、加参与人。"""
        found = _primary(request)
        if found is not None:
            return found
        if request.url.path.endswith("/events"):
            return ok({"event": {"event_id": "ev_1", "app_link": "https://applink/ev_1"}})
        return ok({"attendees": []})

    start = datetime(2026, 12, 10, 2, tzinfo=UTC)
    invitation = Invitation(
        title="周会", start=start, end=start + timedelta(hours=1),
        attendees=(ZHANG, Recipient("ent_9", "外部", "ext@example.com")),
        signature="（某某的管家代发）", label=OWNER_LABEL)
    rec = Recorder(handle)
    async with rec.client() as http:
        receipt = await FeishuInvites(http, _grants, clock=lambda: NOW).send(
            A, invitation, idempotency_key=KEY)
    create, attend = rec.requests[1], rec.requests[2]
    assert create.url.path == "/open-apis/calendar/v4/calendars/cal_me/events"
    assert create.url.params["idempotency_key"] == DIGEST
    assert rec.body(1)["description"] == "（某某的管家代发）"
    assert attend.url.path == "/open-apis/calendar/v4/calendars/cal_me/events/ev_1/attendees"
    assert rec.body(2) == {"attendees": [
        {"type": "user", "user_id": "ou_zhang"},
        {"type": "third_party", "third_party_email": "ext@example.com"}],
        "need_notification": True}
    assert (receipt.external_id, receipt.ref) == ("ev_1", "https://applink/ev_1")


async def test_reply_body_and_cancel() -> None:
    """验收 #17：回复体就是 ``{"rsvp_status": "accept"}``；撤回带 ``need_notification=true``。"""
    rec = Recorder(lambda r: _primary(r) or ok())
    async with rec.client() as http:
        invites = FeishuInvites(http, _grants, clock=lambda: NOW)
        await invites.respond(A, InviteResponse("feishu.calendar", "ev_9", "accepted",
                                                OWNER_LABEL, note="不发给飞书"),
                              idempotency_key=KEY)
        await invites.cancel(A, "ev_1", idempotency_key=KEY)
    reply, cancel = rec.requests[1], rec.requests[3]
    assert (reply.method, reply.url.path) == (
        "POST", "/open-apis/calendar/v4/calendars/cal_me/events/ev_9/reply")
    assert reply.content == b'{"rsvp_status":"accept"}'
    assert (cancel.method, cancel.url.path) == (
        "DELETE", "/open-apis/calendar/v4/calendars/cal_me/events/ev_1")
    assert cancel.url.params["need_notification"] == "true"
