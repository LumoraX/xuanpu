"""对外渠道的假实现（契约稿第 7 节）：认人、发信、发消息、发邀请、回邀请，都在内存里。

- ``FakeOutboundDirectory(contacts=None)`` 是评测的探针模式：对任何非空称呼、任何渠道交回唯一的
  ``Recipient("probe:<称呼>", <称呼>, "probe@invalid")``；
- 给了 ``owner_id`` 时别的主人一个联系人都查不到；``contact_id`` 形如 ``"fake.contact:<序号>"``；
- 各发送器带 ``.sent``；同一主人同一 ``idempotency_key`` 第二次交回第一次的回执、``.sent`` 不增；
  ``fail_next`` 让下一次抛 ``SendRejected``（不算发出）；``raise_after_send`` 让下一次先记下、再抛
  ``TimeoutError``（发出去了，但调用方不知道，测命令总线记 ``unknown``）。
- 回执时间用固定的 ``SENT_AT``，不读真实时钟。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import count
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from server.kernel.connectors.outbound import (
    ChannelNotConnected,
    Invitation,
    InviteResponse,
    OutboundMail,
    OutboundMessage,
    Recipient,
    SendReceipt,
    SendRejected,
    normalize_name,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.connectors.outbound import OutboundChannel
    from server.kernel.scope import Scope

SENT_AT = datetime(2026, 12, 1, 9, tzinfo=UTC)
"""假发送器回执上的发出时间（固定，不读真实时钟）。"""

PROBE_ADDRESS = "probe@invalid"
"""探针模式下收件人的地址。"""

_ALL_CHANNELS: frozenset[OutboundChannel] = frozenset({"mail", "message", "invite"})

T = TypeVar("T")


@dataclass(frozen=True)
class FakeContact:
    """假通讯录里的一位联系人（与 ``tests.contracts.outbound_suite.ContactFixture`` 同形）。"""

    name: str
    aliases: tuple[str, ...] = ()
    channels: tuple[OutboundChannel, ...] = ("mail", "message", "invite")
    address: str = ""


class _FakeSender(Generic[T]):
    """各假发送器共用的：幂等、故障注入、发出记录。"""

    def __init__(self, channel_id: str) -> None:
        """记下渠道 id；发出记录为空。"""
        self.channel_id = channel_id
        self.sent: list[T] = []
        self._receipts: dict[tuple[str, str], SendReceipt] = {}
        self._ids = count(1)
        self._reject: SendRejected | None = None
        self._raise_after = False

    def fail_next(self, code: str, retryable: bool) -> None:
        """下一次发送被对方明确拒绝（抛 ``SendRejected``，不算发出）。"""
        self._reject = SendRejected(code, retryable=retryable)

    def raise_after_send(self) -> None:
        """下一次发送先记下、再抛 ``TimeoutError``（发出去了，调用方不知道）。"""
        self._raise_after = True

    def _deliver(self, scope: Scope, item: object, idempotency_key: str,
                 record: list[Any]) -> SendReceipt:
        """按幂等键发一次：同键交回旧回执；按注入的故障拒绝或发后抛错。"""
        key = (scope.owner_id, idempotency_key)
        if key in self._receipts:
            return self._receipts[key]
        if self._reject is not None:
            rejected, self._reject = self._reject, None
            raise rejected
        n = next(self._ids)
        receipt = SendReceipt(channel_id=self.channel_id, external_id=f"{self.channel_id}:{n}",
                              ref=f"fake://{self.channel_id}/{n}", sent_at=SENT_AT)
        self._receipts[key] = receipt
        record.append(item)
        if self._raise_after:
            self._raise_after = False
            raise TimeoutError("假发送器：已发出，但回执没回来")
        return receipt


class FakeMailSender(_FakeSender[OutboundMail]):
    """假发信器。"""

    async def send(self, scope: Scope, mail: OutboundMail, *,
                   idempotency_key: str) -> SendReceipt:
        """发一封；同键只发一次。"""
        return self._deliver(scope, mail, idempotency_key, self.sent)


class FakeMessageSender(_FakeSender[OutboundMessage]):
    """假发消息器。"""

    async def send(self, scope: Scope, message: OutboundMessage, *,
                   idempotency_key: str) -> SendReceipt:
        """发一条；同键只发一次。"""
        return self._deliver(scope, message, idempotency_key, self.sent)


class FakeInviteSender(_FakeSender[Invitation]):
    """假发邀请器；取消记在 ``.cancelled``（外部 id）。"""

    def __init__(self, channel_id: str) -> None:
        """发出与取消记录都为空。"""
        super().__init__(channel_id)
        self.cancelled: list[str] = []

    async def send(self, scope: Scope, invitation: Invitation, *,
                   idempotency_key: str) -> SendReceipt:
        """发一份邀请；同键只发一次。"""
        return self._deliver(scope, invitation, idempotency_key, self.sent)

    async def cancel(self, scope: Scope, external_id: str, *,
                     idempotency_key: str) -> SendReceipt:
        """取消一份邀请；同键只取消一次。"""
        return self._deliver(scope, external_id, idempotency_key, self.cancelled)


class FakeInviteResponder(_FakeSender[InviteResponse]):
    """假回邀请器（所有日历来源共用一个，测试从目录取出来看 ``.sent``）。"""

    async def respond(self, scope: Scope, response: InviteResponse, *,
                      idempotency_key: str) -> SendReceipt:
        """回一次；同键只回一次。"""
        return self._deliver(scope, response, idempotency_key, self.sent)


class FakeOutboundDirectory:
    """假认人目录与发送器的出处。"""

    def __init__(self, contacts: Sequence[FakeContact] | None = None, *,
                 owner_id: str | None = None,
                 connected: frozenset[OutboundChannel] = _ALL_CHANNELS) -> None:
        """``contacts=None`` 是探针模式；给了 ``owner_id`` 时只有这位主人查得到。"""
        self._probe = contacts is None
        self._contacts = {f"fake.contact:{i}": c
                          for i, c in enumerate(contacts or (), start=1)}
        self._owner_id = owner_id
        self.connected = connected
        self.mail_sender = FakeMailSender("fake.mail")
        self.message_sender = FakeMessageSender("fake.message")
        self.invite_sender = FakeInviteSender("fake.invite")
        self.invite_responder = FakeInviteResponder("fake.invite")

    def sender(self, channel: OutboundChannel
               ) -> FakeMailSender | FakeMessageSender | FakeInviteSender:
        """测试口子：取这个渠道的发送器（``invite`` 交发邀请器）。"""
        if channel == "mail":
            return self.mail_sender
        if channel == "message":
            return self.message_sender
        return self.invite_sender

    def _visible(self, scope: Scope) -> bool:
        """这位主人看不看得到通讯录。"""
        return self._owner_id is None or scope.owner_id == self._owner_id

    @staticmethod
    def _recipient(contact_id: str, contact: FakeContact) -> Recipient:
        """联系人 → 收件人。"""
        return Recipient(contact_id=contact_id, name=contact.name, address=contact.address)

    async def resolve(self, scope: Scope, name: str, *,
                      channel: OutboundChannel | None) -> list[Recipient]:
        """名字或别名归一后全等才算候选；探针模式对任何非空称呼交回一个。"""
        wanted = normalize_name(name)
        if not wanted:
            return []
        if self._probe:
            shown = name.strip()
            return [Recipient(f"probe:{shown}", shown, PROBE_ADDRESS)]
        if not self._visible(scope):
            return []
        return [self._recipient(cid, c) for cid, c in self._contacts.items()
                if (channel is None or channel in c.channels)
                and wanted in {normalize_name(n) for n in (c.name, *c.aliases)}]

    async def get(self, scope: Scope, contact_id: str, *,
                  channel: OutboundChannel) -> Recipient | None:
        """按 id 取；别的主人、没有这个渠道、不认识的都是 ``None``。"""
        if self._probe:
            if not contact_id.startswith("probe:") or len(contact_id) == len("probe:"):
                return None
            return Recipient(contact_id, contact_id.removeprefix("probe:"), PROBE_ADDRESS)
        contact = self._contacts.get(contact_id)
        if contact is None or not self._visible(scope) or channel not in contact.channels:
            return None
        return self._recipient(contact_id, contact)

    def _require(self, channel: OutboundChannel) -> None:
        """没连这个渠道抛 ``ChannelNotConnected``。"""
        if channel not in self.connected:
            raise ChannelNotConnected(channel)

    async def mail(self, scope: Scope) -> FakeMailSender:
        """发信器（每次同一个实例）。"""
        self._require("mail")
        return self.mail_sender

    async def messages(self, scope: Scope) -> FakeMessageSender:
        """发消息器（每次同一个实例）。"""
        self._require("message")
        return self.message_sender

    async def invites(self, scope: Scope) -> FakeInviteSender:
        """发邀请器（每次同一个实例）。"""
        self._require("invite")
        return self.invite_sender

    async def responder(self, scope: Scope, source_id: str) -> FakeInviteResponder:
        """回邀请器（各来源共用同一个实例）；按 ``invite`` 渠道认连没连。"""
        self._require("invite")
        return self.invite_responder
