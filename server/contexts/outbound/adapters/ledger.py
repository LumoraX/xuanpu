"""发送记账包装（N1 稿第 5.6 节「记账包装」，验收 #10）。

飞书邮件与 Gmail 平台不按幂等键去重，所以对外目录交出的每个发送端口都包一层记账：发之前在
``outbound.sent`` 里以 ``snt_<sha256(键)[:26]>`` **只建不改**地写一条 ``sending``——

- 已有 ``sent``（或回邀请、撤回邀请的 ``done``）：交回原回执，不发；
- 已有 ``sending``（上次结果不明）：抛 ``SendRejected("uncertain_previous", retryable=False)``，不发；
- 发成了：改成终态并存回执（不含地址）；
- 对方明确拒了、渠道没连（一个字节都没发出去）：删掉这条 ``sending``，同一个键还能再试；
- 别的异常（超时、5xx、取消）：``sending`` 留着，原样上抛——可能已经发出去了，从不重发。

发送处理函数随后在同一条记录上补依据、署名与拟稿号（``application/sending.py::_record_sent`` 按
文档版本读改写）。记录里只有联系人号与名字，不存地址与正文。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Literal

import anyio

from server.contexts.outbound.adapters.documents import (
    SENT,
    OutboundDocuments,
    SentReceiptRecord,
    SentRecord,
)
from server.contexts.outbound.domain.draft import sent_record_id
from server.kernel.connectors.outbound import ChannelNotConnected, SendReceipt, SendRejected
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.kernel.connectors.outbound import (
        Invitation,
        InviteResponder,
        InviteResponse,
        InviteSender,
        MailSender,
        MessageSender,
        OutboundChannel,
        OutboundMail,
        OutboundMessage,
        Recipient,
    )
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Storage

FinalState = Literal["sent", "done"]
"""记账的终态：发信、发消息、发邀请是 ``sent``（进已发列表）；回邀请、撤回邀请是 ``done``（不进）。"""

UNCERTAIN = "uncertain_previous"
"""同一个键上次结果不明时的拒绝原因。"""

CLEANUP_SECONDS = 5.0
"""确定没发出去时删 ``sending`` 的屏蔽取消时限（秒）。"""

NOT_SENT = (SendRejected, ChannelNotConnected)
"""确定一个字节都没发出去的两种异常。"""


def receipt_of(record: SentReceiptRecord) -> SendReceipt:
    """存下的回执还原成 ``SendReceipt``。"""
    return SendReceipt(channel_id=record.channel_id, external_id=record.external_id,
                       ref=record.ref, sent_at=record.sent_at)


class SendLedger:
    """在 ``outbound.sent`` 上记账：同一个幂等键只发一次。"""

    def __init__(self, *, storage: Callable[[], Storage], clock: Callable[[], datetime]) -> None:
        """注入存储（延迟取）与时钟。"""
        self._storage = storage
        self._clock = clock

    async def run(self, scope: Scope, key: str, *, channel: OutboundChannel,
                  people: tuple[Recipient, ...], label: Label, final: FinalState,
                  call: Callable[[], Awaitable[SendReceipt]]) -> SendReceipt:
        """记账后发一次；见模块说明的五种结局。"""
        sent_id = sent_record_id(key)
        previous = await self._claim(scope, sent_id, channel, people, label)
        if previous is not None:
            return previous
        try:
            receipt = await call()
        except NOT_SENT:
            await self._release(scope, sent_id)
            raise
        await self._finish(scope, sent_id, receipt, final, label)
        return receipt

    async def _claim(self, scope: Scope, sent_id: str, channel: OutboundChannel,
                     people: tuple[Recipient, ...], label: Label) -> SendReceipt | None:
        """只建不改地写 ``sending``；已有记录时按它的状态交回原回执或抛「上次不明」。"""
        record = SentRecord(
            id=sent_id, state="sending", draft_id=None, channel=channel,
            recipient_ids=tuple(p.contact_id for p in people),
            to_names=tuple(p.name for p in people), decision_id=None, basis=None,
            grant_id=None, signed_as=None, receipt=None, cancelled_at=None,
            created_at=self._clock())
        try:
            async with self._storage().unit_of_work(scope) as uow:
                await OutboundDocuments(uow.documents).put_sent(scope, record, label=label,
                                                                expected=None)
        except VersionConflict:
            stored = await OutboundDocuments(self._storage().documents).sent(scope, sent_id)
            if stored is None or stored.value.receipt is None:
                # 记录在但没有回执：上次发到一半结果不明（或刚被另一路占住），不发
                raise SendRejected(UNCERTAIN, retryable=False,
                                   message="同一件事上次发送结果不明，不再重发") from None
            return receipt_of(stored.value.receipt)
        return None

    async def _finish(self, scope: Scope, sent_id: str, receipt: SendReceipt,
                      final: FinalState, label: Label) -> None:
        """发成了：改成终态、存回执（处理函数之后再补依据与署名）。"""
        kept = SentReceiptRecord(receipt.channel_id, receipt.external_id, receipt.ref,
                                 receipt.sent_at)
        async with self._storage().unit_of_work(scope) as uow:
            docs = OutboundDocuments(uow.documents)
            stored = await docs.sent(scope, sent_id)
            if stored is None:
                raise RuntimeError(f"记账 {sent_id} 发之前写下了，发完却读不到")
            await docs.put_sent(scope, replace(stored.value, state=final, receipt=kept),
                                label=label, expected=stored.version)

    async def _release(self, scope: Scope, sent_id: str) -> None:
        """确定没发出去：屏蔽取消删掉 ``sending``，同一个键还能再试。"""
        with anyio.CancelScope(shield=True), anyio.fail_after(CLEANUP_SECONDS):
            async with self._storage().unit_of_work(scope) as uow:
                stored = await OutboundDocuments(uow.documents).sent(scope, sent_id)
                if stored is not None and stored.value.state == "sending":
                    await uow.documents.delete(scope, SENT, sent_id,
                                               expected_version=stored.version)


class LedgeredMailSender:
    """记过账的发信器（实现 ``MailSender``）。"""

    def __init__(self, inner: MailSender, ledger: SendLedger) -> None:
        """包住连接侧的守卫发信器。"""
        self._inner = inner
        self._ledger = ledger
        self.channel_id = inner.channel_id

    async def send(self, scope: Scope, mail: OutboundMail, *,
                   idempotency_key: str) -> SendReceipt:
        """记账后发一封。"""
        return await self._ledger.run(
            scope, idempotency_key, channel="mail", people=mail.to + mail.cc, label=mail.label,
            final="sent",
            call=lambda: self._inner.send(scope, mail, idempotency_key=idempotency_key))


class LedgeredMessageSender:
    """记过账的发消息器（实现 ``MessageSender``）。"""

    def __init__(self, inner: MessageSender, ledger: SendLedger) -> None:
        """包住连接侧的守卫发消息器。"""
        self._inner = inner
        self._ledger = ledger
        self.channel_id = inner.channel_id

    async def send(self, scope: Scope, message: OutboundMessage, *,
                   idempotency_key: str) -> SendReceipt:
        """记账后发一条。"""
        return await self._ledger.run(
            scope, idempotency_key, channel="message", people=(message.to,),
            label=message.label, final="sent",
            call=lambda: self._inner.send(scope, message, idempotency_key=idempotency_key))


class LedgeredInviteSender:
    """记过账的发邀请器（实现 ``InviteSender``）。"""

    def __init__(self, inner: InviteSender, ledger: SendLedger) -> None:
        """包住连接侧的守卫发邀请器。"""
        self._inner = inner
        self._ledger = ledger
        self.channel_id = inner.channel_id

    async def send(self, scope: Scope, invitation: Invitation, *,
                   idempotency_key: str) -> SendReceipt:
        """记账后发一份邀请。"""
        return await self._ledger.run(
            scope, idempotency_key, channel="invite", people=invitation.attendees,
            label=invitation.label, final="sent",
            call=lambda: self._inner.send(scope, invitation, idempotency_key=idempotency_key))

    async def cancel(self, scope: Scope, external_id: str, *,
                     idempotency_key: str) -> SendReceipt:
        """记账后撤回一份邀请；端口不带标签，先记主人的，``cancel_invite`` 在同一条记录上补拟稿的标签。"""
        return await self._ledger.run(
            scope, idempotency_key, channel="invite", people=(), label=OWNER_LABEL,
            final="done",
            call=lambda: self._inner.cancel(scope, external_id, idempotency_key=idempotency_key))


class LedgeredInviteResponder:
    """记过账的回邀请器（实现 ``InviteResponder``）。"""

    def __init__(self, inner: InviteResponder, ledger: SendLedger) -> None:
        """包住连接侧的守卫回邀请器。"""
        self._inner = inner
        self._ledger = ledger
        self.channel_id = inner.channel_id

    async def respond(self, scope: Scope, response: InviteResponse, *,
                      idempotency_key: str) -> SendReceipt:
        """记账后回一次。"""
        return await self._ledger.run(
            scope, idempotency_key, channel="invite", people=(), label=response.label,
            final="done",
            call=lambda: self._inner.respond(scope, response, idempotency_key=idempotency_key))


__all__ = [
    "UNCERTAIN",
    "LedgeredInviteResponder",
    "LedgeredInviteSender",
    "LedgeredMailSender",
    "LedgeredMessageSender",
    "SendLedger",
    "receipt_of",
]
