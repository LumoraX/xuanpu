"""飞书以主人身份发消息、发邮件（第二版 N1，实现 ``MessageSender``、``MailSender``）。

- 消息：``POST /im/v1/messages?receive_id_type=open_id``，用户令牌；``uuid`` 取幂等键 sha256 前 32 位
  （飞书 1 小时内同一 ``uuid`` 只发一条）；署名另起一行接在正文后；
- 邮件：``POST /mail/v1/user_mailboxes/me/messages/send``，纯文本正文，``to``/``cc`` 带姓名与地址，
  ``dedupe_key`` 同样由幂等键导出；重复（409 / 1236005）视为已发；署名空一行接在正文后。

对方明确拒绝（权限不足、外部联系人受限、超限……）抛 ``SendRejected``，``reject_code`` 是
``platform_<飞书错误码>``；超时、5xx、2xx 却读不懂原样上抛（结果不明）。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from plugins.connections._common.errors import TokenRejected, UncertainWriteFailed, parse_written
from plugins.connections._common.sending import (
    rejection,
    send_with_grant,
    short_key,
    with_signature,
)
from plugins.connections.feishu.client import API, RATE_LIMIT_CODE, TOKEN_CODES, FeishuApi
from server.kernel.connectors.outbound import SendReceipt, SendRejected

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import Grant, GrantSource
    from server.kernel.connectors.outbound import OutboundMail, OutboundMessage, Recipient
    from server.kernel.scope import Scope

MAIL_DUPLICATE_CODE = 1236005
"""同一封（同一 ``Message-ID`` / ``dedupe_key``）重发：上一次已经发出去了。"""


def _code(resp: httpx.Response) -> int | None:
    """响应体里的 ``code``；读不出为 None。"""
    try:
        body = resp.json()
    except ValueError:
        return None
    code = body.get("code") if isinstance(body, dict) else None
    return code if isinstance(code, int) else None


def check_feishu_send(resp: httpx.Response, *,
                      accept: frozenset[int] = frozenset()) -> dict[str, Any] | None:
    """检查一次发送的响应，交回 ``data``；``accept`` 里的错误码（重复）交回 None。

    令牌类错误换令牌重试；5xx 结果不明；``code`` 为 0 成功；2xx 却读不懂结果不明；
    其余是对方明确拒绝（限流可以以后再试）。
    """
    code = _code(resp)
    if resp.status_code == 401 or code in TOKEN_CODES:
        raise TokenRejected
    if resp.status_code >= 500:
        raise UncertainWriteFailed(True, f"飞书出错（HTTP {resp.status_code}），发送结果不明")
    if code is not None and code in accept:
        return None
    if resp.is_success and code == 0:
        data = resp.json().get("data")
        return data if isinstance(data, dict) else {}
    if resp.is_success and code is None:
        raise UncertainWriteFailed(False, "飞书的响应格式不对，发送结果不明")
    if code == RATE_LIMIT_CODE:
        raise SendRejected("rate_limited", retryable=True)
    raise rejection(resp.status_code if not resp.is_success else 400, code)


class _FeishuSender:
    """两个发送器共用：会话、发一次、回执。"""

    channel_id: str

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入，``clock`` 给回执时间。"""
        self._api = FeishuApi(http, grants)
        self._http = http
        self._clock = clock

    async def _post(self, scope: Scope, path: str, *, params: Mapping[str, str] | None,
                    body: dict[str, Any], accept: frozenset[int] = frozenset(),
                    ) -> dict[str, Any] | None:
        """带用户令牌发一次，交回 ``data``；对方说重复（``accept`` 里的码）交回 None。"""

        async def call(current: Grant) -> dict[str, Any] | None:
            """用这份授权发出。"""
            resp = await self._http.post(
                f"{API}{path}", params=dict(params) if params else None, json=body,
                headers={"Authorization": f"Bearer {current.access_token}"})
            return check_feishu_send(resp, accept=accept)

        return await send_with_grant(self._api.session(scope), scope, call)

    def _receipt(self, external_id: str, ref: str) -> SendReceipt:
        """回执。"""
        return SendReceipt(channel_id=self.channel_id, external_id=external_id, ref=ref,
                           sent_at=self._clock())


class FeishuMessageSender(_FeishuSender):
    """以主人身份发一条飞书消息（实现 ``MessageSender``）。"""

    channel_id = "feishu.message_send"

    async def send(self, scope: Scope, message: OutboundMessage, *,
                   idempotency_key: str) -> SendReceipt:
        """发一条文本消息给通讯录里的 ``open_id``；同一个键 1 小时内飞书只发一条。"""
        if not message.to.address.startswith("ou_"):
            raise SendRejected("not_feishu_user", retryable=False)
        text = with_signature(message.text, message.signature, separator="\n")
        data = await self._post(scope, "/im/v1/messages", params={"receive_id_type": "open_id"},
                                body={"receive_id": message.to.address, "msg_type": "text",
                                      "content": json.dumps({"text": text}, ensure_ascii=False),
                                      "uuid": short_key(idempotency_key)})
        if data is None:
            raise UncertainWriteFailed(False, "飞书没有交回消息号，发送结果不明")
        message_id = parse_written(lambda: str(data["message_id"]))
        return self._receipt(
            message_id, f"https://applink.feishu.cn/client/message/open?messageId={message_id}")


def _people(people: Sequence[Recipient]) -> list[dict[str, str]]:
    """收件人转飞书邮件的 ``{mail_address, name}``。"""
    return [{"mail_address": p.address, "name": p.name} for p in people]


class FeishuMailSender(_FeishuSender):
    """以主人的飞书邮箱发一封邮件（实现 ``MailSender``；只支持自建应用）。"""

    channel_id = "feishu.mail_send"

    async def send(self, scope: Scope, mail: OutboundMail, *,
                   idempotency_key: str) -> SendReceipt:
        """发一封纯文本邮件；对方说重复（上一次已发出）也交回回执。

        飞书的发信接口没有「回复哪封」的字段：``in_reply_to`` 只决定用哪一家发（对外目录挑），
        这里按新邮件发出。
        """
        dedupe = short_key(idempotency_key)
        body: dict[str, Any] = {
            "subject": mail.subject, "to": _people(mail.to),
            "body_plain_text": with_signature(mail.body, mail.signature, separator="\n\n"),
            "dedupe_key": dedupe}
        if mail.cc:
            body["cc"] = _people(mail.cc)
        data = await self._post(scope, "/mail/v1/user_mailboxes/me/messages/send", params=None,
                                body=body, accept=frozenset({MAIL_DUPLICATE_CODE}))
        if data is None:
            return self._receipt(f"dedupe:{dedupe}", "")
        message_id = parse_written(lambda: str(data["message_id"]))
        return self._receipt(
            message_id, f"https://applink.feishu.cn/client/mail/open?messageId={message_id}")
