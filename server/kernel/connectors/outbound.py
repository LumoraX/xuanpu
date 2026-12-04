"""对外渠道的端口（契约稿第 7 节，真实现归 N1）：发信、发消息、发邀请、回邀请、认人。

规则：

- 这几个发送端口**不过闸**，只许在已放行的 OC 命令的处理函数里调（命令总线的判定就是这次的闸）；
  ``tests/server/test_v2_wiring.py`` 用 import 白名单检查谁能 import 发送类；
- ``idempotency_key`` 必填：同一个键第二次发不能多出一封；
- ``Recipient.address`` 只在出口用：不进事件、不进留痕、不进卡片；
- ``OutboundDirectory.resolve`` 只在主人自己的通讯录来源与记忆实体里找，名字归一（NFKC、去首尾空白、
  ``casefold``）后全等或别名全等才算候选，不做模糊匹配。

值类型一律冻结 dataclass；标注里用到的类型都在运行时导入，``typing.get_type_hints`` 能解析。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— get_type_hints 运行时解析
from typing import TYPE_CHECKING, Literal, Protocol

from server.kernel.errors import InvalidRequestError, NotFoundError, PlatformError
from server.kernel.scope import Label  # noqa: TC001 —— get_type_hints 运行时解析

if TYPE_CHECKING:
    from server.kernel.scope import Scope

OutboundChannel = Literal["mail", "message", "invite"]
"""对外渠道：邮件、即时消息、日程邀请。"""


def normalize_name(name: str) -> str:
    """认人时的名字归一：NFKC、去首尾空白、``casefold``（契约稿第 7 节，开工前收口 C12）。"""
    return unicodedata.normalize("NFKC", name).strip().casefold()


@dataclass(frozen=True)
class Recipient:
    """一个收件人。

    Attributes:
        contact_id: ``"<source_id>:<external_id>"``（通讯录）或 ``"ent_…"``（记忆实体）。
        name: 给人看的名字。
        address: 邮箱、飞书 open_id……只在出口用：不进事件、不进留痕、不进卡片。
    """

    contact_id: str
    name: str
    address: str


@dataclass(frozen=True)
class OutboundMail:
    """一封要发出去的邮件。``signature`` 由 N1 按署名规则给（契约稿第 11.4 节）。"""

    to: tuple[Recipient, ...]
    subject: str
    body: str
    signature: str
    label: Label
    cc: tuple[Recipient, ...] = ()
    in_reply_to: str | None = None
    """回复哪封（外部 id）。"""


@dataclass(frozen=True)
class OutboundMessage:
    """一条要发出去的即时消息。"""

    to: Recipient
    text: str
    signature: str
    label: Label


@dataclass(frozen=True)
class Invitation:
    """一份要发出去的日程邀请。"""

    title: str
    start: datetime
    end: datetime
    attendees: tuple[Recipient, ...]
    signature: str
    label: Label
    location: str | None = None
    notes: str | None = None


@dataclass(frozen=True)
class InviteResponse:
    """对别人发来的邀请的回应。"""

    source_id: str
    event_external_id: str
    response: Literal["accepted", "declined", "tentative"]
    label: Label
    note: str | None = None


@dataclass(frozen=True)
class SendReceipt:
    """发出去之后的回执。

    Attributes:
        channel_id: 哪个连接发的。
        external_id: 对方平台的消息号、事件号。
        ref: 回到原处的链接或句柄。
        sent_at: 发出的时间。
    """

    channel_id: str
    external_id: str
    ref: str
    sent_at: datetime


class MailSender(Protocol):
    """发邮件。只许在已放行的 OC 命令处理函数里调。"""

    channel_id: str

    async def send(self, scope: Scope, mail: OutboundMail, *,
                   idempotency_key: str) -> SendReceipt:
        """发一封；同一 ``idempotency_key`` 第二次交回第一次的回执、不多发。"""
        ...


class MessageSender(Protocol):
    """发即时消息。只许在已放行的 OC 命令处理函数里调。"""

    channel_id: str

    async def send(self, scope: Scope, message: OutboundMessage, *,
                   idempotency_key: str) -> SendReceipt:
        """发一条；同一 ``idempotency_key`` 第二次交回第一次的回执、不多发。"""
        ...


class InviteSender(Protocol):
    """发日程邀请、取消邀请。只许在已放行的 OC 命令处理函数里调。"""

    channel_id: str

    async def send(self, scope: Scope, invitation: Invitation, *,
                   idempotency_key: str) -> SendReceipt:
        """发一份邀请；同一 ``idempotency_key`` 只发一次。"""
        ...

    async def cancel(self, scope: Scope, external_id: str, *,
                     idempotency_key: str) -> SendReceipt:
        """取消已发出的邀请；同一 ``idempotency_key`` 只取消一次。"""
        ...


class InviteResponder(Protocol):
    """回应别人的邀请。只许在已放行的 OC 命令处理函数里调。"""

    channel_id: str

    async def respond(self, scope: Scope, response: InviteResponse, *,
                      idempotency_key: str) -> SendReceipt:
        """回一次；同一 ``idempotency_key`` 只回一次。"""
        ...


class OutboundDirectory(Protocol):
    """认人与取发送器：按主人隔离。"""

    async def resolve(self, scope: Scope, name: str, *,
                      channel: OutboundChannel | None) -> list[Recipient]:
        """按称呼找候选（0..n 个）；名字归一后全等或别名全等，不做模糊匹配。"""
        ...

    async def get(self, scope: Scope, contact_id: str, *,
                  channel: OutboundChannel) -> Recipient | None:
        """按 ``contact_id`` 取在这个渠道上的收件人；查不到为 ``None``。"""
        ...

    async def mail(self, scope: Scope) -> MailSender:
        """主人的发信器；没连或没有发送权限抛 ``ChannelNotConnected``。"""
        ...

    async def messages(self, scope: Scope) -> MessageSender:
        """主人的发消息器；没连抛 ``ChannelNotConnected``。"""
        ...

    async def invites(self, scope: Scope) -> InviteSender:
        """主人的发邀请器；没连抛 ``ChannelNotConnected``。"""
        ...

    async def responder(self, scope: Scope, source_id: str) -> InviteResponder:
        """回应 ``source_id`` 这个日历来源里邀请的回应器；没连抛 ``ChannelNotConnected``。"""
        ...


class RecipientUnknown(NotFoundError):  # noqa: N818 —— 名字由契约稿定
    """``contact_id`` 认不出来。"""

    code = "recipient_unknown"

    def __init__(self, contact_id: str, message: str | None = None) -> None:
        """记下认不出的 ``contact_id``。"""
        super().__init__(message or f"认不出收件人 {contact_id}")
        self.contact_id = contact_id


class ChannelNotConnected(InvalidRequestError):  # noqa: N818 —— 名字由契约稿定
    """主人没连这个渠道，或连了没有发送权限。"""

    code = "channel_not_connected"

    def __init__(self, channel: OutboundChannel, message: str | None = None) -> None:
        """记下是哪个渠道。"""
        super().__init__(message or f"没有连可以发送的 {channel} 渠道")
        self.channel: OutboundChannel = channel


class SendRejected(PlatformError):  # noqa: N818 —— 名字由契约稿定
    """对方平台明确拒了这次发送。

    ``code`` 是错误信封的类属性；拒绝原因放实例属性 ``reject_code``（开工前收口 C10）。
    """

    code = "send_rejected"

    def __init__(self, reject_code: str, *, retryable: bool,
                 message: str | None = None) -> None:
        """记下拒绝原因与能不能重试。"""
        super().__init__(message or f"对方拒绝发送（{reject_code}）")
        self.reject_code = reject_code
        self.retryable = retryable
