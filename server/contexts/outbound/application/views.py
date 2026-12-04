"""三条查询与读视图（契约稿第 13.1 节的 ``DraftView``、``InvitationView``、``SentView``）。

视图里不放地址：拟稿只给收件人的号与名字；已发记录只给名字；邀请只给认出来的组织者号与名字。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.outbound.adapters.documents import stamp
from server.contexts.outbound.application.commands import as_input, reader
from server.contexts.outbound.application.inputs import (
    DraftsParams,
    InvitationsParams,
    SentParams,
)
from server.contexts.outbound.application.invitations import note_reply_pending

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from pydantic import BaseModel

    from server.contexts.outbound.adapters.documents import SentRecord
    from server.contexts.outbound.application.ports import OutboundPorts
    from server.contexts.outbound.domain.draft import DraftRecipient, OutboundDraft
    from server.contexts.outbound.domain.invitation import ReceivedInvitation
    from server.kernel.scope import Scope


def _iso(value: datetime | None) -> str | None:
    """可空时间的视图形状。"""
    return None if value is None else stamp(value)


def _people(items: tuple[DraftRecipient, ...]) -> list[dict[str, str]]:
    """收件人的视图：号与名字，不含地址。"""
    return [{"contact_id": r.contact_id, "name": r.name} for r in items]


def draft_view(d: OutboundDraft) -> dict[str, Any]:
    """``DraftView``（契约稿第 13.1 节，逐字段）。"""
    return {
        "id": d.id, "version": d.version, "channel": d.channel, "to": _people(d.to),
        "cc": _people(d.cc), "subject": d.subject, "body": d.body, "state": d.state,
        "decision_id": d.decision_id, "wait_until": _iso(d.wait_until),
        "on_silence": d.on_silence, "sign_as": d.sign_as, "created_at": stamp(d.created_at),
        "updated_at": stamp(d.updated_at), "trust": d.label.trust, "edited_by": d.edited_by}


def invitation_view(inv: ReceivedInvitation) -> dict[str, Any]:
    """``InvitationView``（逐字段）。"""
    return {
        "id": inv.id, "source_id": inv.source_id, "title": inv.title, "start": stamp(inv.start),
        "end": stamp(inv.end),
        "organizer": {"contact_id": inv.organizer_id, "name": inv.organizer_name},
        "my_response": inv.my_response, "decision_id": inv.decision_id,
        "answered_basis": inv.answered_basis}


def sent_view(rec: SentRecord) -> dict[str, Any]:
    """``SentView``（逐字段；只读，没有撤回入口）。"""
    return {
        "id": rec.id, "draft_id": rec.draft_id, "channel": rec.channel,
        "to": list(rec.to_names),
        "sent_at": _iso(None if rec.receipt is None else rec.receipt.sent_at),
        "basis": rec.basis, "grant_id": rec.grant_id, "signed_as": rec.signed_as,
        "receipt_ref": None if rec.receipt is None else rec.receipt.ref}


async def drafts_query(ports: OutboundPorts, scope: Scope, params: BaseModel) -> dict[str, Any]:
    """查询 ``outbound.drafts``：``{drafts: [DraftView]}``，新建的在前。"""
    p = as_input(DraftsParams, params)
    state = None if p.state == "all" else p.state
    items = await reader(ports).drafts(scope, state=state, limit=p.limit)
    return {"drafts": [draft_view(d) for d in items]}


async def invitations_query(ports: OutboundPorts, scope: Scope, params: BaseModel, *,
                            refresh: Callable[[Scope], Awaitable[None]] | None = None) -> dict[str, Any]:
    """查询 ``outbound.invitations``：``{invitations: [InvitationView]}``，开始早的在前。

    给了 ``refresh`` 先调它（距上次读主日历超过几分钟就再读一次，N1 稿第 5.5 节）。
    """
    p = as_input(InvitationsParams, params)
    if refresh is not None:
        await refresh(scope)
    state = None if p.state == "all" else p.state
    items = await reader(ports).invitations(scope, state=state, limit=p.limit)
    return {"invitations": [invitation_view(i) for i in items]}


async def sent_query(ports: OutboundPorts, scope: Scope, params: BaseModel) -> dict[str, Any]:
    """查询 ``outbound.sent``：``{sent: [SentView]}``，新的在前。"""
    p = as_input(SentParams, params)
    items = await reader(ports).sent_list(scope, limit=p.limit)
    return {"sent": [sent_view(r) for r in items]}


class OutboundReader:
    """``OutboundApi`` 的实现：给管家侧读拟稿与收到的邀请，外加记下在等的回邀请判定号。"""

    def __init__(self, ports: OutboundPorts) -> None:
        """注入端口包。"""
        self._ports = ports

    async def draft(self, scope: Scope, draft_id: str) -> OutboundDraft | None:
        """按号读拟稿。"""
        stored = await reader(self._ports).draft(scope, draft_id)
        return None if stored is None else stored.value

    async def invitation(self, scope: Scope, invitation_id: str) -> ReceivedInvitation | None:
        """按号读收到的邀请。"""
        stored = await reader(self._ports).invitation(scope, invitation_id)
        return None if stored is None else stored.value

    async def waiting_invitations(self, scope: Scope, *,
                                  limit: int = 200) -> list[ReceivedInvitation]:
        """在等主人回复的邀请（按组织者与日期找邀请用），开始早的在前。"""
        return await reader(self._ports).invitations(scope, state="needs_action", limit=limit)

    async def note_reply_pending(self, scope: Scope, invitation_id: str,
                                 decision_id: str) -> bool:
        """管家派的回邀请停在门前：把判定号记在邀请上（过期时据此收回）。"""
        return await note_reply_pending(self._ports, scope, invitation_id, decision_id)


__all__ = [
    "OutboundReader",
    "draft_view",
    "drafts_query",
    "invitation_view",
    "invitations_query",
    "sent_query",
    "sent_view",
]
