"""回邀请与撤回邀请的处理函数与 ``facts`` 钩子（N1 稿第 5.3、5.7 节）。

- ``respond_invite``：邀请必须仍在等、还没开始 → ``responder(source_id).respond`` → 邀请记
  ``answered`` 与依据 → ``InvitationAnswered``。结果不明（超时、5xx）时邀请先记 ``unknown`` 再原样上抛
  （总线记 ``unknown``），之后同一邀请再派回复被钩子拒，从不重发。附言只能来自主人原话或为空；署名（凭授权、久不回时）
  接在附言后面（Google 写进 ``comment``，飞书的回复接口没有附言）。
- ``cancel_invite``：只许主人（拒绝清单之外的双保险：钩子不过闸先拒，处理函数再查）；拟稿必须是
  已发出的邀请 → ``InviteSender.cancel`` → ``InviteCancelled``。邮件、消息发出去就撤不回，没有入口。

邀请的扫描、``InvitationSeen`` 与按授权派发在 ``invitations.py``（Task 6）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import anyio

from server.contexts.outbound.adapters.documents import OutboundDocuments
from server.contexts.outbound.application.commands import (
    DraftNotFound,
    append,
    as_input,
    default_locale,
    is_owner,
    label_of,
    reader,
    refused,
)
from server.contexts.outbound.application.inputs import DraftRef, RespondInvite
from server.contexts.outbound.application.sending import error_code, signature_for
from server.contexts.outbound.domain.draft import sent_record_id
from server.contexts.outbound.domain.facts import cancel_facts, invitation_facts
from server.contexts.outbound.domain.invitation import (
    check_respondable,
    mark_answered,
    mark_unknown,
)
from server.contexts.outbound.events import InvitationAnswered, InviteCancelled
from server.kernel.commands import CommandResult
from server.kernel.connectors.outbound import (
    ChannelNotConnected,
    InviteResponse,
    SendRejected,
)
from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError

if TYPE_CHECKING:
    from pydantic import BaseModel

    from server.contexts.outbound.adapters.documents import Stored
    from server.contexts.outbound.application.ports import OutboundPorts
    from server.contexts.outbound.domain.draft import OutboundDraft
    from server.contexts.outbound.domain.invitation import ReceivedInvitation, Response
    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import GateFacts
    from server.kernel.scope import Scope


class InvitationNotFound(NotFoundError):
    """没有这份收到的邀请。"""

    code = "invitation_not_found"


# ---- 回邀请 ----


async def _invitation(ports: OutboundPorts, scope: Scope,
                      invitation_id: str) -> Stored[ReceivedInvitation]:
    """读一份收到的邀请；没有抛 ``InvitationNotFound``。"""
    stored = await reader(ports).invitation(scope, invitation_id)
    if stored is None:
        raise InvitationNotFound(f"没有邀请 {invitation_id}")
    return stored


async def respond_facts(ports: OutboundPorts, scope: Scope, model: BaseModel) -> GateFacts:
    """``respond_invite`` 的钩子：邀请要在等、没开始；附言带了外来标题就拒。"""
    m = as_input(RespondInvite, model)
    try:
        inv = (await _invitation(ports, scope, m.invitation_id)).value
    except InvitationNotFound as exc:
        raise InvalidRequestError(str(exc)) from exc
    check_respondable(inv, now=ports.clock())
    return invitation_facts(inv, response=m.response, said_as=m.said_as, note=m.note)


def _note_with_signature(note: str | None, signature: str) -> str | None:
    """附言后接署名（主人的名义时署名为空）；两样都没有为 ``None``。"""
    parts = [p for p in (note, signature) if p]
    return "\n".join(parts) if parts else None


async def _record_unknown(ports: OutboundPorts, scope: Scope, invitation_id: str,
                          response: Response, decision_id: str) -> None:
    """回复结果不明：邀请记 ``unknown``（屏蔽取消，调用方随后原样上抛）。"""
    with anyio.CancelScope(shield=True):
        async with ports.storage().unit_of_work(scope) as uow:
            docs = OutboundDocuments(uow.documents)
            stored = await docs.invitation(scope, invitation_id)
            if stored is None:
                raise InvitationNotFound(f"邀请 {invitation_id} 刚才还在，现在读不到")
            await docs.put_invitation(scope, mark_unknown(
                stored.value, response=response, decision_id=decision_id,
                now=ports.clock()), expected=stored.version)


async def respond_invite(ports: OutboundPorts, scope: Scope, model: BaseModel,
                         ctx: CommandContext) -> CommandResult:
    """``outbound.respond_invite``：回一份收到的邀请。"""
    m = as_input(RespondInvite, model)
    stored = await _invitation(ports, scope, m.invitation_id)
    inv = stored.value
    try:
        check_respondable(inv, now=ports.clock())
    except InvalidRequestError as exc:
        return refused(str(exc), invitation_id=inv.id)
    if ctx.basis is None:
        raise ValueError("回邀请没有判定依据：不猜")
    _, signature = await signature_for(ports, scope, ctx, await default_locale(ports, scope))
    response = InviteResponse(source_id=inv.source_id, event_external_id=inv.external_id,
                              response=m.response, label=label_of(ctx),
                              note=_note_with_signature(m.note, signature))
    try:
        directory = ports.require_directory("invite")
        responder = await directory.responder(scope, inv.source_id)
        receipt = await responder.respond(scope, response,
                                          idempotency_key=ctx.idempotency_key or ctx.decision_id)
    except (SendRejected, ChannelNotConnected) as exc:
        return refused(f"没回成：{error_code(exc)}", invitation_id=inv.id,
                       error_code=error_code(exc))
    except Exception:
        # 可能已经回出去了：邀请记结果不明、不再回，原样上抛让总线记 unknown（从不重发）
        await _record_unknown(ports, scope, inv.id, m.response, ctx.decision_id)
        raise
    answered = mark_answered(inv, response=m.response, basis=ctx.basis, grant_id=ctx.grant_id,
                             decision_id=ctx.decision_id, now=ports.clock())
    async with ports.storage().unit_of_work(scope) as uow:
        await OutboundDocuments(uow.documents).put_invitation(scope, answered,
                                                              expected=stored.version)
        append(uow, "outbound.InvitationAnswered", InvitationAnswered(
            invitation_id=inv.id, response=m.response, decision_id=ctx.decision_id,
            basis=ctx.basis, grant_id=ctx.grant_id), inv.label)
    return CommandResult(ok=True, data={"invitation_id": inv.id, "response": m.response},
                         receipt_ref=receipt.ref)


# ---- 撤回邀请 ----


async def _sent_invite(ports: OutboundPorts, scope: Scope,
                       draft_id: str) -> tuple[OutboundDraft, str]:
    """已发出的邀请稿与它在对方平台的事件号；不是就抛 ``InvalidRequestError``。"""
    stored = await reader(ports).draft(scope, draft_id)
    if stored is None:
        raise InvalidRequestError("没有这份拟稿")
    draft = stored.value
    if draft.channel != "invite" or draft.state != "sent" or draft.sent_id is None:
        raise InvalidRequestError("只能撤回已经发出去的邀请；邮件和消息发出去就撤不回")
    sent = await reader(ports).sent(scope, draft.sent_id)
    if sent is None or sent.value.receipt is None:
        raise InvalidRequestError("这份邀请没有发出的回执，撤不回")
    if sent.value.cancelled_at is not None:
        raise InvalidRequestError("这份邀请已经撤回了")
    return draft, sent.value.receipt.external_id


async def _stamp_cancel_record(docs: OutboundDocuments, scope: Scope, record_id: str,
                               draft: OutboundDraft) -> None:
    """撤回的记账记录补上拟稿自己的标签（端口的 ``cancel`` 不带标签，记账先记主人的）。

    与发送一样：记账包装先写、处理函数在同一条记录上补齐。没有记账包装的目录（测试里的假目录）
    没有这条记录，不补。
    """
    record = await docs.sent(scope, record_id)
    if record is not None:
        await docs.put_sent(scope, record.value, label=draft.label, expected=record.version)


async def cancel_facts_hook(ports: OutboundPorts, scope: Scope, model: BaseModel) -> GateFacts:
    """``cancel_invite`` 的钩子：只许主人；拟稿要是已发出的邀请。"""
    if not is_owner(scope):
        raise InvalidRequestError("撤回邀请只许主人本人")
    m = as_input(DraftRef, model)
    draft, _ = await _sent_invite(ports, scope, m.draft_id)
    return cancel_facts(draft)


async def cancel_invite(ports: OutboundPorts, scope: Scope, model: BaseModel,
                        ctx: CommandContext) -> CommandResult:
    """``outbound.cancel_invite``：撤回已发出的邀请 = 发一次取消。

    Raises:
        PermissionDeniedError: 执行者不是主人本人。
    """
    if not is_owner(scope):
        raise PermissionDeniedError("撤回邀请只许主人本人")
    m = as_input(DraftRef, model)
    try:
        draft, external_id = await _sent_invite(ports, scope, m.draft_id)
    except InvalidRequestError as exc:
        return refused(str(exc), draft_id=m.draft_id)
    key = ctx.idempotency_key or ctx.decision_id
    try:
        sender = await ports.require_directory("invite").invites(scope)
        receipt = await sender.cancel(scope, external_id, idempotency_key=key)
    except (SendRejected, ChannelNotConnected) as exc:
        return refused(f"没撤回：{error_code(exc)}", draft_id=draft.id,
                       error_code=error_code(exc))
    async with ports.storage().unit_of_work(scope) as uow:
        docs = OutboundDocuments(uow.documents)
        sent = await docs.sent(scope, draft.sent_id or "")
        if sent is None:
            raise DraftNotFound(f"拟稿 {draft.id} 的已发记录刚才还在，现在读不到")
        await docs.put_sent(scope, replace(sent.value, cancelled_at=ports.clock()),
                            label=draft.label, expected=sent.version)
        await _stamp_cancel_record(docs, scope, sent_record_id(key), draft)
        append(uow, "outbound.InviteCancelled", InviteCancelled(
            draft_id=draft.id, decision_id=ctx.decision_id, receipt_ref=receipt.ref),
            draft.label)
    return CommandResult(ok=True, data={"draft_id": draft.id}, receipt_ref=receipt.ref)


__all__ = [
    "InvitationNotFound",
    "cancel_facts_hook",
    "cancel_invite",
    "respond_facts",
    "respond_invite",
]
