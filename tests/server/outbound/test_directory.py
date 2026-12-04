"""对外目录 ``LedgerOutboundDirectory``（N1 稿第 5.6 节）：认人（验收 #19）、选哪一家、缓存、记账（验收 #10
的存储一侧）。"""

from __future__ import annotations

import pytest

from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory, contact_ref
from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.domain.draft import sent_record_id
from server.kernel.connectors.outbound import (
    ChannelNotConnected,
    InviteResponse,
    OutboundMail,
    OutboundMessage,
    Recipient,
    SendRejected,
)
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict
from tests.fakes.scope import scope_for
from tests.server.outbound.channels import directory_world

A = scope_for("own_a")
B = scope_for("own_b")


def _mail(*to: Recipient) -> OutboundMail:
    """一封主人的邮件。"""
    return OutboundMail(to=to, subject="周五", body="改到三点", signature="", label=OWNER_LABEL)


async def test_pending_memory_email_is_not_a_candidate() -> None:
    """验收 #19 前半：记忆里 ``contact.email`` 的出处是 ``pending`` 时不当候选。"""
    w = directory_world()
    await w.person("own_a", "老王", email="wang@example.com", provenance="pending")
    assert await w.directory.resolve(A, "老王", channel="mail") == []
    await w.person("own_a", "老王", email="wang2@example.com", provenance="verified")
    await w.clock.advance(61)
    [found] = await w.directory.resolve(A, "老王", channel="mail")
    assert found.address == "wang2@example.com" and found.contact_id.startswith("ent_")


async def test_memory_and_contacts_same_name_two_addresses() -> None:
    """验收 #19 后半：记忆与通讯录各一个同名不同地址 → 2 个候选；同地址只算一个。"""
    w = directory_world()
    w.contacts.seed(A, name="老张", emails=("z1@example.com",))
    await w.person("own_a", "老张", email="z2@example.com")
    found = await w.directory.resolve(A, "老张", channel="mail")
    assert sorted(r.address for r in found) == ["z1@example.com", "z2@example.com"]
    await w.person("own_a", "老张", email="z1@example.com")
    await w.clock.advance(61)
    assert len(await w.directory.resolve(A, "老张", channel="mail")) == 2


async def test_message_only_feishu_and_alias_bridge() -> None:
    """发消息只认飞书通讯录；记忆实体的别名桥到飞书同名联系人。"""
    w = directory_world()
    zhang = w.contacts.seed(A, name="张伟", emails=("zw@example.com",))
    await w.person("own_a", "老张", aliases=("张伟",), email="zw@example.com")
    [r] = await w.directory.resolve(A, "老张", channel="message")
    assert r.contact_id == contact_ref("own_a", "feishu.contact", zhang.external_id)
    assert zhang.external_id not in r.contact_id
    assert r.address == zhang.external_id
    assert await w.directory.get(A, r.contact_id, channel="message") == r
    entity = (await w.directory.resolve(A, "老张", channel="mail"))[0]
    assert entity.contact_id.startswith("ent_")
    assert await w.directory.get(A, entity.contact_id, channel="message") == r


async def test_non_feishu_contacts_cannot_receive_messages() -> None:
    """别家通讯录里的人没有 ``open_id``：发消息认不出，发信照常。"""
    w = directory_world()
    from tests.fakes.sources import FakeContacts

    google = FakeContacts(source_id="google.contact")
    w.sources.connect("own_a", "contact", google)
    google.seed(A, name="李强", emails=("li@example.com",))
    assert await w.directory.resolve(A, "李强", channel="message") == []
    [r] = await w.directory.resolve(A, "李强", channel="invite")
    assert r.address == "li@example.com"


async def test_isolation_and_unknown_ids() -> None:
    """别的主人查不到、按号也取不到；不认识的来源与实体号是 ``None``。"""
    w = directory_world()
    c = w.contacts.seed(A, name="老周", emails=("zhou@example.com",))
    entity = await w.person("own_a", "老周", email="zhou@example.com")
    assert await w.directory.resolve(B, "老周", channel=None) == []
    assert await w.directory.get(B, contact_ref("own_a", "feishu.contact", c.external_id),
                                 channel="mail") is None
    assert await w.directory.get(B, contact_ref("own_b", "feishu.contact", c.external_id),
                                 channel="mail") is None
    assert await w.directory.get(A, f"feishu.contact:{c.external_id}", channel="mail") is None
    assert await w.directory.get(B, entity, channel="mail") is None
    assert await w.directory.get(A, "other.contact:1", channel="mail") is None
    assert await w.directory.get(A, "ent_999", channel="mail") is None


async def test_contact_id_opaque_and_found_after_restart() -> None:
    """联系人号不含外部 id；进程里没记过这个号（重启过）时现查通讯录也能取回同一个人。"""
    w = directory_world()
    w.contacts.seed(A, name="张伟", emails=("zw@example.com",))
    [r] = await w.directory.resolve(A, "张伟", channel="mail")
    fresh = LedgerOutboundDirectory(senders=lambda: w.channels, sources=lambda: w.sources,
                                    memory=lambda: w.memory, storage=lambda: w.storage,
                                    clock=lambda: w.clock.now)
    assert await fresh.get(A, r.contact_id, channel="mail") == r
    assert await fresh.get(B, r.contact_id, channel="mail") is None


async def test_resolve_cached_sixty_seconds() -> None:
    """同一称呼 60 秒内不再读通讯录；过了再读。"""
    w = directory_world()
    w.contacts.seed(A, name="老张", emails=("z@example.com",))
    assert len(await w.directory.resolve(A, "老张", channel="mail")) == 1
    w.contacts.fail_next(RuntimeError("不该再读"))
    await w.clock.advance(59)
    assert len(await w.directory.resolve(A, " 老张 ", channel="mail")) == 1
    await w.clock.advance(2)
    with pytest.raises(RuntimeError):
        await w.directory.resolve(A, "老张", channel="mail")


async def test_identify_by_email_and_open_id() -> None:
    """按地址认组织者：通讯录的邮箱、飞书的 ``open_id``、记忆里主人说过的邮箱；陌生地址 ``None``。"""
    w = directory_world()
    c = w.contacts.seed(A, name="老周", emails=("Zhou@Example.com",))
    entity = await w.person("own_a", "王总", email="wang@example.com")
    by_mail = await w.directory.identify(A, "zhou@example.com")
    assert by_mail is not None
    assert by_mail.contact_id == contact_ref("own_a", "feishu.contact", c.external_id)
    by_id = await w.directory.identify(A, c.external_id)
    assert by_id is not None and by_id.name == "老周"
    by_memory = await w.directory.identify(A, "wang@example.com")
    assert by_memory is not None and by_memory.contact_id == entity
    assert await w.directory.identify(A, "nobody@example.com") is None
    assert await w.directory.identify(B, "zhou@example.com") is None


async def test_pick_channels_and_not_connected() -> None:
    """发邀请用主日历那一家，回邀请用邀请来的那一家；没连抛 ``ChannelNotConnected``。"""
    w = directory_world(connected=frozenset({"invite"}))
    await w.directory.invites(A)
    await w.directory.responder(A, "google.calendar")
    assert ("invite", "feishu.calendar") in w.channels.calls
    assert ("respond", "google.calendar") in w.channels.calls
    with pytest.raises(ChannelNotConnected) as e:
        await w.directory.mail(A)
    assert e.value.channel == "mail"
    none = directory_world(primary_calendar=None)
    with pytest.raises(ChannelNotConnected):
        await none.directory.invites(A)


async def test_no_channel_senders_means_not_connected() -> None:
    """连接侧的发送器没接上：发什么都抛 ``ChannelNotConnected``。"""
    w = directory_world()
    bare = LedgerOutboundDirectory(senders=lambda: None, sources=lambda: w.sources,
                                   memory=lambda: w.memory, storage=lambda: w.storage,
                                   clock=lambda: w.clock.now)
    with pytest.raises(ChannelNotConnected):
        await bare.messages(A)


async def test_ledger_sent_record_and_same_key() -> None:
    """发成了：记录 ``sent`` 带回执、名字，不带地址；同键再发交回原回执，假发送器只收到一次。"""
    w = directory_world()
    zhang = Recipient("feishu.contact:1", "老张", "zhang@example.com")
    sender = await w.directory.mail(A)
    r1 = await sender.send(A, _mail(zhang), idempotency_key="k1")
    r2 = await (await w.directory.mail(A)).send(A, _mail(zhang), idempotency_key="k1")
    assert r1 == r2 and len(w.channels.mail.sent) == 1
    stored = await OutboundDocuments(w.storage.documents).sent(A, sent_record_id("k1"))
    assert stored is not None
    rec = stored.value
    assert (rec.state, rec.channel, rec.to_names, rec.recipient_ids) == (
        "sent", "mail", ("老张",), ("feishu.contact:1",))
    assert "zhang@example.com" not in repr(rec)


async def test_ledger_sending_is_uncertain() -> None:
    """上次结果不明（记录停在 ``sending``）：再发抛 ``uncertain_previous``，不发。"""
    w = directory_world()
    zhang = Recipient("feishu.contact:1", "老张", "zhang@example.com")
    w.channels.mail.raise_after_send()
    with pytest.raises(TimeoutError):
        await (await w.directory.mail(A)).send(A, _mail(zhang), idempotency_key="k1")
    with pytest.raises(SendRejected) as e:
        await (await w.directory.mail(A)).send(A, _mail(zhang), idempotency_key="k1")
    assert (e.value.reject_code, e.value.retryable) == ("uncertain_previous", False)
    assert len(w.channels.mail.sent) == 1


async def test_ledger_rejected_releases_key() -> None:
    """对方明确拒了：删掉 ``sending``，同一个键还能再发。"""
    w = directory_world()
    zhang = Recipient("feishu.contact:1", "老张", "ou_zhang")
    message = OutboundMessage(to=zhang, text="到了", signature="", label=OWNER_LABEL)
    w.channels.message.fail_next("blocked", False)
    with pytest.raises(SendRejected):
        await (await w.directory.messages(A)).send(A, message, idempotency_key="m1")
    assert await OutboundDocuments(w.storage.documents).sent(A, sent_record_id("m1")) is None
    await (await w.directory.messages(A)).send(A, message, idempotency_key="m1")
    assert w.channels.message.sent == [message]


async def test_ledger_respond_and_cancel_are_done_not_listed() -> None:
    """回邀请、撤回邀请也记账，终态 ``done``，不进已发列表。"""
    w = directory_world()
    resp = InviteResponse("feishu.calendar", "ev1", "accepted", OWNER_LABEL)
    await (await w.directory.responder(A, "feishu.calendar")).respond(A, resp,
                                                                       idempotency_key="r1")
    await (await w.directory.responder(A, "feishu.calendar")).respond(A, resp,
                                                                       idempotency_key="r1")
    await (await w.directory.invites(A)).cancel(A, "ev9", idempotency_key="c1")
    assert len(w.channels.responder.sent) == 1
    docs = OutboundDocuments(w.storage.documents)
    for key in ("r1", "c1"):
        stored = await docs.sent(A, sent_record_id(key))
        assert stored is not None and stored.value.state == "done"
    assert await docs.sent_list(A, limit=10) == []


async def test_ledger_existing_record_without_receipt_blocks() -> None:
    """另一路刚占住同一个键（只建不改）：这一路不发。"""
    w = directory_world()
    zhang = Recipient("feishu.contact:1", "老张", "zhang@example.com")
    w.channels.mail.raise_after_send()
    with pytest.raises(TimeoutError):
        await (await w.directory.mail(A)).send(A, _mail(zhang), idempotency_key="k1")
    stored = await OutboundDocuments(w.storage.documents).sent(A, sent_record_id("k1"))
    assert stored is not None and stored.value.state == "sending"
    with pytest.raises(VersionConflict):
        async with w.storage.unit_of_work(A) as uow:
            await OutboundDocuments(uow.documents).put_sent(A, stored.value, label=OWNER_LABEL,
                                                            expected=None)
