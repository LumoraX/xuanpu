"""对外上下文的文档存储（N1 稿第 4 节「Exportable」）：三个集合，只用通用文档存储。

- ``outbound.draft``：拟稿（只存收件人的 ``contact_id``、称呼与名字，不存地址）；
- ``outbound.invitation``：收到的邀请（标题只存摘要）；
- ``outbound.sent``：已发记录（号由幂等键导出；不存正文、不存地址）。

由 W0b 的文档导出带走、注销时删干净。时间一律存成 UTC 微秒精度的 ISO 字串，可按字典序比较。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.outbound.domain.draft import DraftRecipient, InviteSpec, OutboundDraft
from server.contexts.outbound.domain.invitation import ReceivedInvitation

if TYPE_CHECKING:
    from server.kernel.connectors.outbound import OutboundChannel
    from server.kernel.gate.ports import Basis
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, DocumentStore

DRAFTS = "outbound.draft"
"""拟稿集合。"""

INVITATIONS = "outbound.invitation"
"""收到的邀请集合。"""

SENT = "outbound.sent"
"""已发记录集合。"""

COLLECTIONS = (DRAFTS, INVITATIONS, SENT)
"""本上下文的三个集合。"""


def stamp(value: datetime) -> str:
    """时间存成字串：要求带时区，换成 UTC 后取微秒精度的 ISO 格式。"""
    if value.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _opt_stamp(value: datetime | None) -> str | None:
    """可空时间存成字串。"""
    return None if value is None else stamp(value)


def _time(raw: str) -> datetime:
    """字串还原成时间。"""
    return datetime.fromisoformat(raw)


def _opt_time(raw: str | None) -> datetime | None:
    """可空字串还原成时间。"""
    return None if raw is None else _time(raw)


@dataclass(frozen=True)
class Stored[T]:
    """读出来的值与它的文档版本（写回时比较交换用）。"""

    value: T
    version: int


@dataclass(frozen=True)
class SentReceiptRecord:
    """平台回执（不含地址）。"""

    channel_id: str
    external_id: str
    ref: str
    sent_at: datetime


@dataclass(frozen=True)
class SentRecord:
    """一条已发记录（集合 ``outbound.sent``）。

    Attributes:
        id: ``snt_`` 加幂等键 sha256 的前 26 位。
        state: ``sending``（记账包装发之前写下）或 ``sent``。
        draft_id: 哪份拟稿；记账包装先写时还不知道，为 ``None``。
        channel: 渠道。
        recipient_ids: 收件人与抄送的联系人号。
        to_names: 给人看的名字。
        decision_id: 判定号。
        basis: 依据。
        grant_id: 用到的长期授权。
        signed_as: 署名身份。
        receipt: 平台回执。
        cancelled_at: 邀请撤回的时间。
        created_at: 建记录的时间。
    """

    id: str
    state: str
    draft_id: str | None
    channel: OutboundChannel | None
    recipient_ids: tuple[str, ...]
    to_names: tuple[str, ...]
    decision_id: str | None
    basis: Basis | None
    grant_id: str | None
    signed_as: str | None
    receipt: SentReceiptRecord | None
    cancelled_at: datetime | None
    created_at: datetime


def _recipients_json(items: tuple[DraftRecipient, ...]) -> list[dict[str, str]]:
    """收件人存成字典列表。"""
    return [{"contact_id": r.contact_id, "said_as": r.said_as, "name": r.name} for r in items]


def _recipients_of(raw: list[dict[str, str]]) -> tuple[DraftRecipient, ...]:
    """字典列表还原成收件人。"""
    return tuple(DraftRecipient(r["contact_id"], r["said_as"], r["name"]) for r in raw)


def draft_body(d: OutboundDraft) -> dict[str, Any]:
    """拟稿的文档正文（id 是文档 id，标签是文档标签，都不进正文）。"""
    invite = None if d.invite is None else {
        "title": d.invite.title, "start": stamp(d.invite.start), "end": stamp(d.invite.end),
        "location": d.invite.location}
    return {
        "version": d.version, "channel": d.channel, "to": _recipients_json(d.to),
        "cc": _recipients_json(d.cc), "subject": d.subject, "body": d.body, "invite": invite,
        "in_reply_to": d.in_reply_to, "answers": d.answers, "deadline": _opt_stamp(d.deadline),
        "locale": d.locale, "origin": d.origin, "source_message_id": d.source_message_id,
        "state": d.state, "decision_id": d.decision_id, "wait_until": _opt_stamp(d.wait_until),
        "on_silence": d.on_silence, "sign_as": d.sign_as, "sent_id": d.sent_id,
        "edited_by": d.edited_by, "created_at": stamp(d.created_at),
        "updated_at": stamp(d.updated_at), "superseded": list(d.superseded),
        "sending_key": d.sending_key}


def draft_of(doc: Document) -> OutboundDraft:
    """文档还原成拟稿。"""
    b = doc.body
    raw_invite = b["invite"]
    invite = None if raw_invite is None else InviteSpec(
        raw_invite["title"], _time(raw_invite["start"]), _time(raw_invite["end"]),
        raw_invite["location"])
    return OutboundDraft(
        id=doc.id, version=b["version"], channel=b["channel"], to=_recipients_of(b["to"]),
        cc=_recipients_of(b["cc"]), subject=b["subject"], body=b["body"], invite=invite,
        in_reply_to=b["in_reply_to"], answers=b["answers"], deadline=_opt_time(b["deadline"]),
        locale=b["locale"], origin=b["origin"], source_message_id=b["source_message_id"],
        state=b["state"], decision_id=b["decision_id"], wait_until=_opt_time(b["wait_until"]),
        on_silence=b["on_silence"], sign_as=b["sign_as"], sent_id=b["sent_id"],
        label=doc.label, edited_by=b["edited_by"], created_at=_time(b["created_at"]),
        updated_at=_time(b["updated_at"]), superseded=tuple(b["superseded"]),
        # 加这个字段之前写下的拟稿没有它：那时不会有占住的发送，就是 None
        sending_key=b.get("sending_key"))


def invitation_body(inv: ReceivedInvitation) -> dict[str, Any]:
    """收到的邀请的文档正文。"""
    return {
        "source_id": inv.source_id, "external_id": inv.external_id, "title": inv.title,
        "start": stamp(inv.start), "end": stamp(inv.end), "organizer_id": inv.organizer_id,
        "organizer_name": inv.organizer_name, "my_response": inv.my_response,
        "state": inv.state, "seen_needs_action": inv.seen_needs_action,
        "created_at": stamp(inv.created_at), "updated_at": stamp(inv.updated_at),
        "decision_id": inv.decision_id, "response": inv.response,
        "answered_basis": inv.answered_basis, "answered_grant_id": inv.answered_grant_id}


def invitation_of(doc: Document) -> ReceivedInvitation:
    """文档还原成收到的邀请。"""
    b = doc.body
    return ReceivedInvitation(
        id=doc.id, source_id=b["source_id"], external_id=b["external_id"], title=b["title"],
        start=_time(b["start"]), end=_time(b["end"]), organizer_id=b["organizer_id"],
        organizer_name=b["organizer_name"], my_response=b["my_response"], state=b["state"],
        seen_needs_action=b["seen_needs_action"], label=doc.label,
        created_at=_time(b["created_at"]), updated_at=_time(b["updated_at"]),
        decision_id=b["decision_id"], response=b["response"],
        answered_basis=b["answered_basis"], answered_grant_id=b["answered_grant_id"])


def sent_body(rec: SentRecord) -> dict[str, Any]:
    """已发记录的文档正文。"""
    receipt = None if rec.receipt is None else {
        "channel_id": rec.receipt.channel_id, "external_id": rec.receipt.external_id,
        "ref": rec.receipt.ref, "sent_at": stamp(rec.receipt.sent_at)}
    return {
        "state": rec.state, "draft_id": rec.draft_id, "channel": rec.channel,
        "recipient_ids": list(rec.recipient_ids), "to_names": list(rec.to_names),
        "decision_id": rec.decision_id, "basis": rec.basis, "grant_id": rec.grant_id,
        "signed_as": rec.signed_as, "receipt": receipt,
        "cancelled_at": _opt_stamp(rec.cancelled_at), "created_at": stamp(rec.created_at)}


def sent_of(doc: Document) -> SentRecord:
    """文档还原成已发记录。"""
    b = doc.body
    raw = b["receipt"]
    receipt = None if raw is None else SentReceiptRecord(
        raw["channel_id"], raw["external_id"], raw["ref"], _time(raw["sent_at"]))
    return SentRecord(
        id=doc.id, state=b["state"], draft_id=b["draft_id"], channel=b["channel"],
        recipient_ids=tuple(b["recipient_ids"]), to_names=tuple(b["to_names"]),
        decision_id=b["decision_id"], basis=b["basis"], grant_id=b["grant_id"],
        signed_as=b["signed_as"], receipt=receipt, cancelled_at=_opt_time(b["cancelled_at"]),
        created_at=_time(b["created_at"]))


class OutboundDocuments:
    """三个集合的读写；写都按文档版本比较交换（``expected=None`` 表示新建）。"""

    def __init__(self, documents: DocumentStore) -> None:
        """注入文档存储（事务里给 ``uow.documents``，只读时给 ``storage.documents``）。"""
        self._docs = documents

    async def draft(self, scope: Scope, draft_id: str) -> Stored[OutboundDraft] | None:
        """按号读拟稿；没有交回 ``None``。"""
        doc = await self._docs.get(scope, DRAFTS, draft_id)
        return None if doc is None else Stored(draft_of(doc), doc.version)

    async def put_draft(self, scope: Scope, draft: OutboundDraft, *, expected: int | None) -> int:
        """写拟稿；交回新的文档版本。"""
        doc = await self._docs.put(scope, DRAFTS, draft.id, draft_body(draft),
                                   label=draft.label, expected_version=expected)
        return doc.version

    async def draft_by_decision(self, scope: Scope,
                                decision_id: str) -> Stored[OutboundDraft] | None:
        """挂着这个判定号的拟稿；没有交回 ``None``。"""
        page = await self._docs.query(scope, DRAFTS, where={"decision_id": decision_id},
                                      limit=1)
        if not page.items:
            return None
        doc = page.items[0]
        return Stored(draft_of(doc), doc.version)

    async def drafts(self, scope: Scope, *, state: str | None,
                     limit: int) -> list[OutboundDraft]:
        """拟稿列表，新建的在前；``state=None`` 是全部。"""
        where = None if state is None else {"state": state}
        page = await self._docs.query(scope, DRAFTS, where=where, order_by="-created_at",
                                      limit=limit)
        return [draft_of(doc) for doc in page.items]

    async def invitation(self, scope: Scope,
                         invitation_id: str) -> Stored[ReceivedInvitation] | None:
        """按号读收到的邀请。"""
        doc = await self._docs.get(scope, INVITATIONS, invitation_id)
        return None if doc is None else Stored(invitation_of(doc), doc.version)

    async def put_invitation(self, scope: Scope, inv: ReceivedInvitation, *,
                             expected: int | None) -> int:
        """写收到的邀请；交回新的文档版本。"""
        doc = await self._docs.put(scope, INVITATIONS, inv.id, invitation_body(inv),
                                   label=inv.label, expected_version=expected)
        return doc.version

    async def invitations(self, scope: Scope, *, state: str | None,
                          limit: int) -> list[ReceivedInvitation]:
        """收到的邀请，开始早的在前；``state=None`` 是全部。"""
        where = None if state is None else {"state": state}
        page = await self._docs.query(scope, INVITATIONS, where=where, order_by="start",
                                      limit=limit)
        return [invitation_of(doc) for doc in page.items]

    async def sent(self, scope: Scope, sent_id: str) -> Stored[SentRecord] | None:
        """按号读已发记录。"""
        doc = await self._docs.get(scope, SENT, sent_id)
        return None if doc is None else Stored(sent_of(doc), doc.version)

    async def put_sent(self, scope: Scope, rec: SentRecord, *, label: Label,
                       expected: int | None) -> int:
        """写已发记录；交回新的文档版本。"""
        doc = await self._docs.put(scope, SENT, rec.id, sent_body(rec), label=label,
                                   expected_version=expected)
        return doc.version

    async def sent_list(self, scope: Scope, *, limit: int) -> list[SentRecord]:
        """已发出的记录（不含还在 ``sending`` 的），新的在前。"""
        page = await self._docs.query(scope, SENT, where={"state": "sent"},
                                      order_by="-created_at", limit=limit)
        return [sent_of(doc) for doc in page.items]


__all__ = [
    "COLLECTIONS",
    "DRAFTS",
    "INVITATIONS",
    "SENT",
    "OutboundDocuments",
    "SentReceiptRecord",
    "SentRecord",
    "Stored",
    "stamp",
]
