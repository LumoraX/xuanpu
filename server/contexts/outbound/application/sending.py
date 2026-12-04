"""发送的处理函数与 ``facts`` 钩子（N1 稿第 5.3、5.7 节）。

``send_*``：读拟稿（门后执行时还要求拟稿挂的判定就是这一次）→ 目录取每个收件人的地址（取不到
``RecipientUnknown``，不发）→ 按依据署名 → 取发送端口 → 以 ``idempotency_key or decision_id`` 发 →
同一事务：拟稿 ``sent``、``outbound.sent`` 记依据与署名、``outbound.Sent``。

- 对方明确拒了、收件人认不出、渠道没连：拟稿 ``failed``，``SendFailed(outcome="failed")``，交回
  ``ok=False``（总线记 ``failed``）；
- 别的异常（超时、5xx 等）：``SendFailed(outcome="unknown")``、拟稿 ``failed`` 后原样上抛，总线记
  ``unknown``，**从不重发**，同一幂等键再来被 R0 挡住。

过闸绑定拟稿版本（全分支评审 #1）：管家发送必带 ``draft_version``，钩子按那一版算事实；门后执行时若
之后最后一次改稿是管家改的（主人没看过的内容），作废这次判定、不发——即使订阅还没把拟稿记成在等、
``edit_draft`` 没来得及收回。主人改过的照发最新一版（稿第 5.2 节）。

同一份稿只发一次（全分支评审 #2）：记账按幂等键去重挡不住两次不同键的发送，所以调发送端口之前先
``claim``——在拟稿上按文档版本比较并设置记下这次的幂等键；没占到、或看到已被占住的不发。

主人不带 ``draft_id`` 直接发（「更多」里）：处理函数当场建稿再发（验收 #11）。发送端口不过闸，只在这里
与 ``invites.py``（已放行的命令里）调。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.outbound.adapters.documents import (
    OutboundDocuments,
    SentReceiptRecord,
    SentRecord,
)
from server.contexts.outbound.application.commands import (
    DraftNotFound,
    DraftRequest,
    append,
    as_input,
    build_draft,
    invite_of,
    is_owner,
    reader,
    refused,
    store_new,
)
from server.contexts.outbound.application.inputs import SendInput
from server.contexts.outbound.domain.draft import (
    DraftConflict,
    DraftRecipient,
    OutboundDraft,
    butler_edited_since,
    claim,
    mark_failed,
    mark_sent,
    new_draft,
    sent_record_id,
    supersede,
)
from server.contexts.outbound.domain.facts import check_sendable, draft_facts
from server.contexts.outbound.domain.signature import sign_as, signature_text
from server.contexts.outbound.events import SendFailed, Sent
from server.kernel.commands import CommandResult
from server.kernel.connectors.outbound import (
    ChannelNotConnected,
    Invitation,
    OutboundMail,
    OutboundMessage,
    RecipientUnknown,
    SendRejected,
)
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydantic import BaseModel

    from server.contexts.outbound.application.inputs import RecipientIn
    from server.contexts.outbound.application.ports import OutboundPorts
    from server.contexts.outbound.domain.signature import Locale, SignAs
    from server.kernel.commands import CommandContext
    from server.kernel.connectors.outbound import (
        OutboundChannel,
        OutboundDirectory,
        Recipient,
        SendReceipt,
    )
    from server.kernel.gate.ports import GateFacts
    from server.kernel.scope import Scope

MISSING_VERSION = "管家发送要带 draft_version（拟稿版本），批准才绑得住那一版"
"""管家发送没带版本时的理由。"""

IN_FLIGHT = "这份拟稿正在发，不再发一次"
"""没占到拟稿时的理由。"""

BUTLER_EDITED = "这次批准之后管家又改过这份拟稿，主人没看过新的一版，不发"
"""门后执行时发现管家改过稿的理由。"""

FAILED_ERRORS = (SendRejected, RecipientUnknown, ChannelNotConnected)
"""明确没发出去的三种：拟稿 ``failed``，交回 ``ok=False``。"""


def error_code(exc: Exception) -> str:
    """失败的短码：对方平台的拒绝原因，或错误信封的 ``code``，或异常类名。"""
    if isinstance(exc, SendRejected):
        return exc.reject_code
    code = getattr(exc, "code", None)
    return code if isinstance(code, str) else type(exc).__name__


async def signature_for(ports: OutboundPorts, scope: Scope, ctx: CommandContext,
                        locale: str) -> tuple[SignAs, str]:
    """按判定依据与主人的对外名义定署名身份与文案（依据为空抛 ``ValueError``，不猜）。"""
    sign = sign_as(ctx.basis, await ports.outward().outward_mode(scope))
    profile = await ports.profiles().profile(scope)
    lang: Locale = "zh" if locale == "zh" else "en"
    return sign, signature_text(sign, locale=lang, name=profile.display_name)


def _loose(items: list[RecipientIn]) -> tuple[DraftRecipient, ...]:
    """入参收件人 → 拟稿收件人；只为算事实，名字暂用称呼或号。"""
    return tuple(DraftRecipient(r.contact_id, r.said_as, r.said_as or r.contact_id)
                 for r in items)


def inline_facts(ports: OutboundPorts, m: SendInput, channel: OutboundChannel) -> GateFacts:
    """主人不带拟稿直接发：从入参临时拼一份稿算事实（上限、形状不对照样抛错，不过闸）。"""
    draft = new_draft(
        draft_id="", channel=channel, to=_loose(m.to), cc=_loose(m.cc), subject=m.subject,
        body=m.body, invite=invite_of(m, channel), in_reply_to=m.in_reply_to,
        deadline=m.deadline, locale=m.locale or "zh", origin="owner_said",
        source_message_id=None, label=OWNER_LABEL, now=ports.clock(), limits=ports.limits())
    return replace(draft_facts(draft), draft_ref=None, carried_labels=())


def send_facts(ports: OutboundPorts,
               channel: OutboundChannel) -> Callable[[Scope, BaseModel], Awaitable[GateFacts]]:
    """发送命令的 ``facts`` 钩子：读拟稿、查三种拒绝、算事实（不过闸的错抛 ``InvalidRequestError``）。

    只读、不改任何东西。
    """

    async def hook(scope: Scope, model: BaseModel) -> GateFacts:
        """读一次拟稿，交回事实。"""
        m = as_input(SendInput, model)
        draft: OutboundDraft | None = None
        if m.draft_id is not None:
            stored = await reader(ports).draft(scope, m.draft_id)
            if stored is None:
                raise InvalidRequestError("没有这份拟稿")
            draft = stored.value
        check_sendable(draft, channel, owner=is_owner(scope))
        if draft is not None:
            problem = version_problem(draft, m.draft_version, owner=is_owner(scope))
            if problem is not None:
                raise InvalidRequestError(problem)
            return draft_facts(draft)
        return inline_facts(ports, m, channel)

    return hook


def version_problem(draft: OutboundDraft, version: int | None, *, owner: bool) -> str | None:
    """当场发送时带的版本对不对：管家必带；带了就要是当前版本。"""
    if version is None:
        return None if owner else MISSING_VERSION
    if version != draft.version:
        return f"拟稿已改过（现在是第 {draft.version} 版，不是第 {version} 版），按新版本再发"
    return None


def _matches(draft: OutboundDraft, ctx: CommandContext) -> bool:
    """门后执行：拟稿挂的就是这次判定；拟稿还没被订阅记成在等（事件晚到）时，只要这次判定没被作废也算。"""
    if draft.decision_id is not None:
        return draft.decision_id == ctx.decision_id and draft.state == "pending"
    return draft.state == "draft" and ctx.decision_id not in draft.superseded


def _not_ready(draft: OutboundDraft, channel: OutboundChannel,
               ctx: CommandContext) -> str | None:
    """这份稿现在能不能发；不能交回原因。"""
    if draft.channel != channel:
        return f"这份拟稿的渠道是 {draft.channel}，不是 {channel}"
    if ctx.deferred:
        return None if _matches(draft, ctx) else "拟稿已改过或已不在等这件事，不发"
    return None if draft.state == "draft" else f"这份拟稿现在是 {draft.state}，不能再发"


async def _addresses(directory: OutboundDirectory, scope: Scope,
                     items: tuple[DraftRecipient, ...],
                     channel: OutboundChannel) -> tuple[Recipient, ...]:
    """发送时才经目录取地址；取不到抛 ``RecipientUnknown``。"""
    out: list[Recipient] = []
    for item in items:
        recipient = await directory.get(scope, item.contact_id, channel=channel)
        if recipient is None:
            raise RecipientUnknown(item.contact_id)
        out.append(recipient)
    return tuple(out)


async def _deliver(directory: OutboundDirectory, scope: Scope, draft: OutboundDraft,
                   signature: str, key: str) -> SendReceipt:
    """按渠道取发送端口并发出去。"""
    to = await _addresses(directory, scope, draft.to, draft.channel)
    cc = await _addresses(directory, scope, draft.cc, draft.channel)
    if draft.channel == "mail":
        mail = OutboundMail(to=to, subject=draft.subject or "", body=draft.body,
                            signature=signature, label=draft.label, cc=cc,
                            in_reply_to=draft.in_reply_to)
        return await (await directory.mail(scope)).send(scope, mail, idempotency_key=key)
    if draft.channel == "message":
        message = OutboundMessage(to=to[0], text=draft.body, signature=signature,
                                  label=draft.label)
        return await (await directory.messages(scope)).send(scope, message, idempotency_key=key)
    invite = draft.invite
    if invite is None:
        raise ValueError(f"邀请稿 {draft.id} 没有起止")
    invitation = Invitation(title=invite.title, start=invite.start, end=invite.end,
                            attendees=to + cc, signature=signature, label=draft.label,
                            location=invite.location, notes=draft.body or None)
    return await (await directory.invites(scope)).send(scope, invitation, idempotency_key=key)


async def _supersede(ports: OutboundPorts, scope: Scope, draft_id: str, decision_id: str) -> None:
    """门后执行发现管家改过稿：作废这次判定（在等的回到 ``draft``，晚到的请求不再拉回）。"""
    async with ports.storage().unit_of_work(scope) as uow:
        docs = OutboundDocuments(uow.documents)
        stored = await docs.draft(scope, draft_id)
        if stored is None:
            raise DraftNotFound(f"拟稿 {draft_id} 刚才还在，现在读不到")
        new = supersede(stored.value, decision_id, now=ports.clock())
        if new is not stored.value:
            await docs.put_draft(scope, new, expected=stored.version)


async def _bound_problem(ports: OutboundPorts, scope: Scope, draft: OutboundDraft,
                         m: SendInput, ctx: CommandContext) -> str | None:
    """这次发送绑定的版本还成不成立；门后执行时管家改过稿就作废判定并交回原因。"""
    if m.draft_id is None:
        return None
    if not ctx.deferred:
        return version_problem(draft, m.draft_version, owner=is_owner(scope))
    if m.draft_version is None:
        return None if is_owner(scope) else MISSING_VERSION
    if butler_edited_since(draft, m.draft_version):
        await _supersede(ports, scope, draft.id, ctx.decision_id)
        return BUTLER_EDITED
    return None


async def _claim(ports: OutboundPorts, scope: Scope, draft_id: str, channel: OutboundChannel,
                 ctx: CommandContext) -> OutboundDraft | str:
    """发之前占住拟稿（比较并设置）；交回占住后的稿，或不发的原因。"""
    key = ctx.idempotency_key or ctx.decision_id
    try:
        async with ports.storage().unit_of_work(scope) as uow:
            docs = OutboundDocuments(uow.documents)
            stored = await docs.draft(scope, draft_id)
            if stored is None:
                return "没有这份拟稿"
            if stored.value.sending_key is not None:
                return IN_FLIGHT
            problem = _not_ready(stored.value, channel, ctx)
            if problem is not None:
                return problem
            held = claim(stored.value, key, now=ports.clock())
            await docs.put_draft(scope, held, expected=stored.version)
    except (VersionConflict, DraftConflict):
        # 读到之后、写回之前被别的发送占住或改过：输家不发
        return IN_FLIGHT
    return held


async def _record_failure(ports: OutboundPorts, scope: Scope, draft: OutboundDraft,
                          ctx: CommandContext, *, outcome: str, code: str) -> None:
    """没发出去或结果不明：拟稿 ``failed`` 与 ``SendFailed`` 同一事务。"""
    async with ports.storage().unit_of_work(scope) as uow:
        docs = OutboundDocuments(uow.documents)
        stored = await docs.draft(scope, draft.id)
        if stored is None:
            raise DraftNotFound(f"拟稿 {draft.id} 刚才还在，现在读不到")
        await docs.put_draft(scope, mark_failed(stored.value, now=ports.clock()),
                             expected=stored.version)
        append(uow, "outbound.SendFailed", SendFailed(
            draft_id=draft.id, channel=draft.channel, decision_id=ctx.decision_id,
            outcome=outcome, error_code=code), draft.label)  # type: ignore[arg-type]


async def _record_sent(ports: OutboundPorts, scope: Scope, draft: OutboundDraft,
                       ctx: CommandContext, sign: SignAs, receipt: SendReceipt,
                       key: str) -> str:
    """发出去了：拟稿 ``sent``、已发记录记依据与署名、``Sent``，同一事务；交回已发记录号。"""
    sent_id = sent_record_id(key)
    now = ports.clock()
    recipients = draft.to + draft.cc
    async with ports.storage().unit_of_work(scope) as uow:
        docs = OutboundDocuments(uow.documents)
        stored = await docs.draft(scope, draft.id)
        if stored is None:
            raise DraftNotFound(f"拟稿 {draft.id} 刚才还在，现在读不到")
        await docs.put_draft(scope, mark_sent(stored.value, sent_id=sent_id, sign_as=sign,
                                              now=now), expected=stored.version)
        ledger = await docs.sent(scope, sent_id)
        record = SentRecord(
            id=sent_id, state="sent", draft_id=draft.id, channel=draft.channel,
            recipient_ids=tuple(r.contact_id for r in recipients),
            to_names=tuple(r.name for r in recipients), decision_id=ctx.decision_id,
            basis=ctx.basis, grant_id=ctx.grant_id, signed_as=sign,
            receipt=SentReceiptRecord(receipt.channel_id, receipt.external_id, receipt.ref,
                                      receipt.sent_at),
            cancelled_at=None, created_at=now if ledger is None else ledger.value.created_at)
        await docs.put_sent(scope, record, label=draft.label,
                            expected=None if ledger is None else ledger.version)
        append(uow, "outbound.Sent", Sent(
            draft_id=draft.id, channel=draft.channel,
            recipient_ids=list(record.recipient_ids), decision_id=ctx.decision_id,
            basis=ctx.basis, grant_id=ctx.grant_id, signed_as=sign,  # type: ignore[arg-type]
            receipt_ref=receipt.ref), draft.label)
    return sent_id


async def send_draft(ports: OutboundPorts, scope: Scope, draft: OutboundDraft,
                     ctx: CommandContext) -> CommandResult:
    """发一份已经能发的稿：署名、发送、按三种结局落库。"""
    sign, signature = await signature_for(ports, scope, ctx, draft.locale)
    key = ctx.idempotency_key or ctx.decision_id
    try:
        directory = ports.require_directory(draft.channel)
        receipt = await _deliver(directory, scope, draft, signature, key)
    except FAILED_ERRORS as exc:
        await _record_failure(ports, scope, draft, ctx, outcome="failed", code=error_code(exc))
        return refused(f"没发出去：{error_code(exc)}", draft_id=draft.id,
                       error_code=error_code(exc))
    except Exception as exc:
        # 可能已经发出去了：记结果不明、拟稿不再发，原样上抛让总线记 unknown（从不重发）
        await _record_failure(ports, scope, draft, ctx, outcome="unknown", code=error_code(exc))
        raise
    sent_id = await _record_sent(ports, scope, draft, ctx, sign, receipt, key)
    return CommandResult(ok=True, data={"draft_id": draft.id, "sent_id": sent_id,
                                        "signed_as": sign}, receipt_ref=receipt.ref)


async def _draft_for(ports: OutboundPorts, scope: Scope, m: SendInput, channel: OutboundChannel,
                     ctx: CommandContext) -> OutboundDraft | CommandResult:
    """要发的稿：带了号就读；主人不带号就当场建稿（发 ``DraftCreated``）。"""
    if m.draft_id is not None:
        stored = await reader(ports).draft(scope, m.draft_id)
        return refused("没有这份拟稿") if stored is None else stored.value
    if not is_owner(scope):
        return refused("管家对外一律先拟稿：发送要带 draft_id")
    req = DraftRequest(m, channel, m.to, "owner_said", OWNER_LABEL)
    try:
        draft = await build_draft(ports, scope, req)
    except (InvalidRequestError, ChannelNotConnected) as exc:
        return refused(str(exc))
    await store_new(ports, scope, draft)
    return draft


def send_handler(ports: OutboundPorts, channel: OutboundChannel) -> Callable[
        [Scope, BaseModel, CommandContext], Awaitable[CommandResult]]:
    """``outbound.send_<channel>`` 的处理函数。"""

    async def handle(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """发一份稿（或主人当场建稿再发）。"""
        m = as_input(SendInput, model)
        draft = await _draft_for(ports, scope, m, channel, ctx)
        if isinstance(draft, CommandResult):
            return draft
        problem = await _bound_problem(ports, scope, draft, m, ctx)
        if problem is not None:
            return refused(problem, draft_id=draft.id)
        held = await _claim(ports, scope, draft.id, channel, ctx)
        if isinstance(held, str):
            return refused(held, draft_id=draft.id)
        return await send_draft(ports, scope, held, ctx)

    return handle


__all__ = [
    "BUTLER_EDITED",
    "FAILED_ERRORS",
    "MISSING_VERSION",
    "error_code",
    "inline_facts",
    "send_draft",
    "send_facts",
    "send_handler",
    "signature_for",
    "version_problem",
]
