"""Gmail 发信（第二版 N1，实现 ``MailSender``）：``users.messages.send``，``raw`` 是 RFC 5322 原文。

- 原文由标准库 ``email.message.EmailMessage`` 生成；``Message-ID`` 由幂等键导出
  （``<sha256(键)[:32]@xuanpu>``），同一个键两次生成的原文一样；
- 回复一封时先读原邮件的 ``Message-ID``、``References`` 与 ``threadId``，带上 ``In-Reply-To``、
  ``References``，并放进同一个会话；
- 署名空一行接在正文后。Gmail 不按 ``Message-ID`` 去重，重发由对外目录的记账挡住。
"""

from __future__ import annotations

import base64
from email.headerregistry import Address
from email.message import EmailMessage
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import parse_written
from plugins.connections._common.sending import (
    check_send_status,
    read_before_send,
    send_with_grant,
    short_key,
    with_signature,
)
from plugins.connections.google.client import GoogleApi
from server.kernel.connectors.outbound import SendReceipt

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import Grant, GrantSource
    from plugins.connections.google.client import GoogleSession
    from server.kernel.connectors.outbound import OutboundMail, Recipient
    from server.kernel.scope import Scope

MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
SEND_URL = f"{MESSAGES_URL}/send"


def message_id_for(idempotency_key: str) -> str:
    """幂等键导出的 ``Message-ID``。"""
    return f"<{short_key(idempotency_key)}@xuanpu>"


def _addresses(people: Sequence[Recipient]) -> list[Address]:
    """收件人转邮件地址头（姓名按 RFC 2047 编码由标准库做）。"""
    return [Address(display_name=p.name, addr_spec=p.address) for p in people]


def build_raw(mail: OutboundMail, *, sender: str, idempotency_key: str,
              reply: dict[str, str] | None) -> str:
    """生成邮件原文并做 base64url；``reply`` 是原邮件的 ``message_id`` 与 ``references``。"""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = _addresses(mail.to)
    if mail.cc:
        msg["Cc"] = _addresses(mail.cc)
    msg["Subject"] = mail.subject
    msg["Message-ID"] = message_id_for(idempotency_key)
    if reply is not None and reply["message_id"]:
        msg["In-Reply-To"] = reply["message_id"]
        msg["References"] = f"{reply['references']} {reply['message_id']}".strip()
    msg.set_content(with_signature(mail.body, mail.signature, separator="\n\n"))
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


class GoogleMailSender:
    """Gmail 发信器（实现 ``MailSender``）。"""

    channel_id = "google.mail_send"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入，``clock`` 给回执时间。"""
        self._api = GoogleApi(http, grants)
        self._http = http
        self._clock = clock

    async def _original(self, session: GoogleSession, external_id: str) -> dict[str, str]:
        """读要回复的那封：``Message-ID``、``References`` 与 ``threadId``（读不到算确定没发）。"""
        resp = await read_before_send(session.request(
            "GET", f"{MESSAGES_URL}/{quote(external_id, safe='')}",
            params={"format": "metadata"}))
        item: dict[str, Any] = resp.json()
        headers = {h["name"].lower(): h["value"]
                   for h in item.get("payload", {}).get("headers", [])}
        return {"message_id": headers.get("message-id", ""),
                "references": headers.get("references", ""),
                "thread_id": str(item.get("threadId", ""))}

    async def send(self, scope: Scope, mail: OutboundMail, *,
                   idempotency_key: str) -> SendReceipt:
        """发一封；对方明确拒绝抛 ``SendRejected``，超时与 5xx 原样上抛（结果不明）。"""
        session = self._api.session(scope)
        grant = await session.grant()
        reply = (None if mail.in_reply_to is None
                 else await self._original(session, mail.in_reply_to))
        body: dict[str, Any] = {"raw": build_raw(mail, sender=grant.account,
                                                 idempotency_key=idempotency_key, reply=reply)}
        if reply is not None and reply["thread_id"]:
            body["threadId"] = reply["thread_id"]

        async def post(current: Grant) -> httpx.Response:
            """用这份授权发出。"""
            resp = await self._http.post(
                SEND_URL, json=body, headers={"Authorization": f"Bearer {current.access_token}"})
            check_send_status(resp)
            return resp

        resp = await send_with_grant(session, scope, post)
        sent_id = parse_written(lambda: str(resp.json()["id"]))
        return SendReceipt(channel_id=self.channel_id, external_id=sent_id,
                           ref=f"https://mail.google.com/mail/u/0/#sent/{sent_id}",
                           sent_at=self._clock())
