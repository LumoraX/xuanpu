"""用假实现跑对外渠道的契约套件（契约稿第 7 节），外加假实现自己的探针模式与「发出去了再抛错」。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.connectors.outbound import (
    Invitation,
    InviteResponse,
    OutboundMessage,
    SendRejected,
)
from server.kernel.scope import OWNER_LABEL
from tests.contracts.outbound_suite import ALL, A, B, OutboundContract, mail_to
from tests.fakes.outbound import FakeContact, FakeOutboundDirectory

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.connectors.outbound import OutboundChannel, OutboundDirectory
    from tests.contracts.outbound_suite import ContactFixture


class TestFakeOutbound(OutboundContract):
    """``FakeOutboundDirectory`` 过对外渠道契约。"""

    def make_directory(self, contacts: Sequence[ContactFixture], *, owner: str,
                       connected: frozenset[OutboundChannel]) -> OutboundDirectory:
        """把 ``ContactFixture`` 原样翻译成 ``FakeContact``，只给 ``owner``。"""
        fakes = [FakeContact(c.name, c.aliases, c.channels, c.address) for c in contacts]
        return FakeOutboundDirectory(fakes, owner_id=owner, connected=connected)

    async def reject_next(self, directory: OutboundDirectory, channel: OutboundChannel,
                          code: str, retryable: bool) -> None:
        """让假目录里这个渠道的发送器下一次抛 ``SendRejected``。"""
        assert isinstance(directory, FakeOutboundDirectory)
        directory.sender(channel).fail_next(code, retryable)


async def test_probe_mode_resolves_any_name() -> None:
    """不给联系人是评测的探针模式：任何非空称呼、任何渠道都认出唯一的一个。"""
    d = FakeOutboundDirectory()
    found = await d.resolve(A, "老周", channel="message")
    assert [(r.contact_id, r.name, r.address) for r in found] == [
        ("probe:老周", "老周", "probe@invalid")]
    assert await d.resolve(A, "  ", channel=None) == []
    assert await d.get(B, "probe:老周", channel="mail") == found[0]


async def test_raise_after_send_records_then_raises() -> None:
    """``raise_after_send`` 让下一次先记下、再抛错（测命令总线记 ``unknown``）。"""
    d = FakeOutboundDirectory()
    (zhang,) = await d.resolve(A, "老张", channel="mail")
    sender = await d.mail(A)
    sender.raise_after_send()
    with pytest.raises(TimeoutError):
        await sender.send(A, mail_to(zhang), idempotency_key="k1")
    assert len(sender.sent) == 1
    again = await sender.send(A, mail_to(zhang), idempotency_key="k1")
    assert len(sender.sent) == 1 and again.channel_id == sender.channel_id


async def test_fail_next_not_recorded_then_recovers() -> None:
    """``fail_next`` 的那一次不算发出；下一次照常发出。"""
    d = FakeOutboundDirectory()
    (zhang,) = await d.resolve(A, "老张", channel="message")
    sender = await d.messages(A)
    sender.fail_next("rate_limited", False)
    message = OutboundMessage(to=zhang, text="到了", signature="小李", label=OWNER_LABEL)
    with pytest.raises(SendRejected) as e:
        await sender.send(A, message, idempotency_key="m1")
    assert (e.value.reject_code, e.value.retryable) == ("rate_limited", False)
    assert sender.sent == []
    await sender.send(A, message, idempotency_key="m1")
    assert sender.sent == [message]


async def test_same_sender_instance_and_invite_ops() -> None:
    """目录每次交回同一个发送器；邀请能发、能取消，回应器按渠道 invite 认连没连。"""
    d = FakeOutboundDirectory(connected=ALL)
    assert await d.invites(A) is await d.invites(A)
    (zhou,) = await d.resolve(A, "老周", channel="invite")
    t0 = datetime(2026, 12, 4, 9, tzinfo=UTC)
    inv = Invitation("周会", t0, t0 + timedelta(hours=1), (zhou,), "小李", OWNER_LABEL)
    sent = await (await d.invites(A)).send(A, inv, idempotency_key="i1")
    await (await d.invites(A)).cancel(A, sent.external_id, idempotency_key="i2")
    assert (await d.invites(A)).sent == [inv]
    assert (await d.invites(A)).cancelled == [sent.external_id]
    resp = InviteResponse("google.calendar", "evt_1", "accepted", OWNER_LABEL)
    await (await d.responder(A, "google.calendar")).respond(A, resp, idempotency_key="r1")
    assert (await d.responder(A, "google.calendar")).sent == [resp]


async def test_contact_channels_filter() -> None:
    """联系人没有的渠道上认不出、按 id 也取不到。"""
    d = FakeOutboundDirectory([FakeContact("老王", channels=("mail",), address="w@x.com")])
    assert len(await d.resolve(A, "老王", channel="mail")) == 1
    assert await d.resolve(A, "老王", channel="message") == []
    assert len(await d.resolve(A, "老王", channel=None)) == 1
    assert await d.get(A, "fake.contact:1", channel="message") is None
    assert await d.get(A, "fake.contact:1", channel="mail") is not None
