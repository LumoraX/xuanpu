"""拟稿的三条命令（N1 稿第 5.2、5.7 节）：建稿、改稿、丢稿，与发送共用的建稿助手。

- 建稿：收件人经目录认出名字（只存号、称呼、名字，不存地址），标签取这次输入里最严的；
- 改稿：主人改在等的稿只加版本，批准时发最新一版；管家改在等的稿先 ``Gate.withdraw``，拟稿回到
  ``draft``，要再发得重新过闸；
- 丢稿：只许主人；在等时以主人身份 ``Gate.resolve(approved=False)``，门后执行作废。

建稿、改稿是主人地盘里的改动，交回撤回句柄（反向命令：丢稿、改回原样）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ulid import ULID

from server.contexts.outbound.adapters.documents import OutboundDocuments, stamp
from server.contexts.outbound.application.inputs import (
    ContentFields,
    CreateDraft,
    DraftRef,
    EditDraft,
)
from server.contexts.outbound.domain.draft import (
    DraftRecipient,
    InviteSpec,
    OutboundDraft,
    discard,
    edit,
    new_draft,
    strictest,
)
from server.contexts.outbound.events import DraftCreated, DraftDiscarded, DraftEdited
from server.kernel.commands import CommandResult
from server.kernel.connectors.outbound import ChannelNotConnected
from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from pydantic import BaseModel

    from server.contexts.outbound.application.inputs import RecipientIn
    from server.contexts.outbound.application.ports import OutboundPorts
    from server.contexts.outbound.domain.draft import DraftOrigin, EditedBy
    from server.contexts.outbound.domain.signature import Locale
    from server.kernel.commands import CommandContext
    from server.kernel.connectors.outbound import OutboundChannel
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import UnitOfWork

DISCARD_COMMAND = "outbound.discard_draft"
"""建稿的反向命令。"""

WITHDRAW_REASON = "拟稿改了，要重新给你看"
"""管家改在等的稿时收回判定的理由（稿第 5.2 节）。"""


class DraftNotFound(NotFoundError):
    """没有这份拟稿（或属于别的主人）。"""

    code = "draft_not_found"


def is_owner(scope: Scope) -> bool:
    """执行者是不是主人本人。"""
    return scope.actor.kind == "owner" and scope.actor.id == scope.owner_id


def as_input[M: BaseModel](model_type: type[M], model: BaseModel) -> M:
    """处理函数收到的入参还原成具体模型；对不上是登记写错了，抛 ``TypeError``。"""
    if not isinstance(model, model_type):
        raise TypeError(f"入参应是 {model_type.__name__}，收到 {type(model).__name__}")
    return model


def refused(reason: str, **data: Any) -> CommandResult:
    """不办：给人看的一句话。"""
    return CommandResult(ok=False, data=dict(data), reason=reason)


def reader(ports: OutboundPorts) -> OutboundDocuments:
    """事务外的只读文档。"""
    return OutboundDocuments(ports.storage().documents)


def append(uow: UnitOfWork, name: str, event: BaseModel, label: Label) -> None:
    """在事务里登记一条本上下文的事件；载荷由登记的模型先校验过（只放引用，不放地址与正文）。"""
    uow.events.append(name, event.model_dump(mode="json"), label=label)


async def default_locale(ports: OutboundPorts, scope: Scope) -> Locale:
    """拟稿缺省语言：主人资料的语言以 ``zh`` 开头用中文，其余用英文（署名文案只有这两种）。"""
    profile = await ports.profiles().profile(scope)
    return "zh" if profile.locale.lower().startswith("zh") else "en"


async def named(ports: OutboundPorts, scope: Scope, items: list[RecipientIn],
                channel: OutboundChannel) -> tuple[DraftRecipient, ...]:
    """收件人经目录认出名字；认不出抛 ``InvalidRequestError``（不回显号与地址）。"""
    directory = ports.require_directory(channel)
    out: list[DraftRecipient] = []
    for item in items:
        recipient = await directory.get(scope, item.contact_id, channel=channel)
        if recipient is None:
            raise InvalidRequestError(f"认不出收件人「{item.said_as or '按号选的那一位'}」")
        out.append(DraftRecipient(item.contact_id, item.said_as, recipient.name))
    return tuple(out)


def invite_of(m: ContentFields, channel: OutboundChannel) -> InviteSpec | None:
    """入参里的邀请：只有邀请稿有；起止缺一个就交回 ``None``（交给拟稿校验报错）。"""
    if channel != "invite" or m.start is None or m.end is None:
        return None
    return InviteSpec(m.subject or "", m.start, m.end, m.location)


@dataclass(frozen=True)
class DraftRequest:
    """建一份稿需要的：内容、渠道、收件人、来历与标签。"""

    content: ContentFields
    channel: OutboundChannel
    to: list[RecipientIn]
    origin: DraftOrigin
    label: Label


async def build_draft(ports: OutboundPorts, scope: Scope, req: DraftRequest) -> OutboundDraft:
    """按入参造一份新稿（不写库）。

    Raises:
        InvalidRequestError: 收件人认不出、上限或形状不对。
        ChannelNotConnected: 对外目录还没接上。
    """
    m = req.content
    return new_draft(
        draft_id=f"drf_{ULID()}", channel=req.channel,
        to=await named(ports, scope, req.to, req.channel),
        cc=await named(ports, scope, m.cc, req.channel), subject=m.subject, body=m.body,
        invite=invite_of(m, req.channel), in_reply_to=m.in_reply_to, deadline=m.deadline,
        locale=m.locale or await default_locale(ports, scope), origin=req.origin,
        source_message_id=None, label=req.label, now=ports.clock(), limits=ports.limits())


async def store_new(ports: OutboundPorts, scope: Scope, draft: OutboundDraft) -> int:
    """新稿写库并发 ``DraftCreated``；交回文档版本。"""
    async with ports.storage().unit_of_work(scope) as uow:
        version = await OutboundDocuments(uow.documents).put_draft(scope, draft, expected=None)
        append(uow, "outbound.DraftCreated", DraftCreated(
            draft_id=draft.id, channel=draft.channel,
            recipient_ids=[r.contact_id for r in draft.to + draft.cc], origin=draft.origin),
            draft.label)
    return version


def label_of(ctx: CommandContext) -> Label:
    """这次输入里最严的标签；没有标签（主人本人、没用到数据）就是主人的。"""
    return strictest(ctx.labels) if ctx.labels else OWNER_LABEL


async def create_draft(ports: OutboundPorts, scope: Scope, model: BaseModel,
                       ctx: CommandContext) -> CommandResult:
    """``outbound.create_draft``：拟一份稿，交回拟稿号与撤回句柄（反向是丢稿）。"""
    m = as_input(CreateDraft, model)
    req = DraftRequest(m, m.channel, m.to, ctx.origin.value, label_of(ctx))
    try:
        draft = await build_draft(ports, scope, req)
    except (InvalidRequestError, ChannelNotConnected) as exc:
        return refused(str(exc))
    await store_new(ports, scope, draft)
    handle = await ports.undo().register(scope, command=DISCARD_COMMAND,
                                         inverse={"draft_id": draft.id},
                                         summary="丢掉刚拟的对外稿")
    return CommandResult(ok=True, data={"draft_id": draft.id, "version": draft.version},
                         undo=handle)


async def _changes(ports: OutboundPorts, scope: Scope, m: EditDraft,
                   draft: OutboundDraft) -> dict[str, Any]:
    """改稿入参里给了的字段 → 拟稿字段；收件人认出名字，邀请的起止、地点、标题并成一份。"""
    given = m.model_fields_set - {"draft_id", "expected_version"}
    changes: dict[str, Any] = {}
    for key in ("to", "cc"):
        if key in given:
            changes[key] = await named(ports, scope, getattr(m, key) or [], draft.channel)
    for key in ("subject", "body", "deadline", "locale"):
        if key in given:
            changes[key] = getattr(m, key)
    if "body" in changes and changes["body"] is None:
        raise InvalidRequestError("正文不能清空")
    invite_keys = given & {"start", "end", "location", "subject"}
    if draft.invite is not None and invite_keys:
        old = draft.invite
        changes["invite"] = InviteSpec(
            m.subject if "subject" in given and m.subject is not None else old.title,
            m.start if "start" in given and m.start is not None else old.start,
            m.end if "end" in given and m.end is not None else old.end,
            m.location if "location" in given else old.location)
    elif draft.invite is None and given & {"start", "end", "location"}:
        raise InvalidRequestError("只有邀请稿才有会议的起止与地点")
    return changes


def _inverse(draft: OutboundDraft, keys: set[str], new_version: int) -> dict[str, Any]:
    """改稿的反向命令入参：把改过的字段改回原样。"""
    inverse: dict[str, Any] = {"draft_id": draft.id, "expected_version": new_version}
    for key in ("to", "cc"):
        if key in keys:
            inverse[key] = [{"contact_id": r.contact_id, "said_as": r.said_as}
                            for r in getattr(draft, key)]
    for key in ("subject", "body", "locale"):
        if key in keys:
            inverse[key] = getattr(draft, key)
    if "deadline" in keys:
        inverse["deadline"] = None if draft.deadline is None else stamp(draft.deadline)
    if "invite" in keys and draft.invite is not None:
        inverse.update(start=stamp(draft.invite.start), end=stamp(draft.invite.end),
                       location=draft.invite.location, subject=draft.invite.title)
    return inverse


async def edit_draft(ports: OutboundPorts, scope: Scope, model: BaseModel,
                     ctx: CommandContext) -> CommandResult:
    """``outbound.edit_draft``：改稿（稿第 5.2 节）。

    Raises:
        DraftNotFound: 没有这份拟稿。
        DraftConflict: 版本不符、已发、已丢（HTTP 409 ``draft_conflict``）。
    """
    m = as_input(EditDraft, model)
    stored = await reader(ports).draft(scope, m.draft_id)
    if stored is None:
        raise DraftNotFound(f"没有拟稿 {m.draft_id}")
    draft = stored.value
    by: EditedBy = "owner" if is_owner(scope) else "butler"
    try:
        changes = await _changes(ports, scope, m, draft)
    except (InvalidRequestError, ChannelNotConnected) as exc:
        return refused(str(exc))
    edited = edit(draft, expected_version=m.expected_version, by=by, changes=changes,
                  label=label_of(ctx), now=ports.clock(), limits=ports.limits())
    if draft.state == "pending" and by == "butler" and draft.decision_id is not None:
        # 主人看过的内容不能被管家悄悄换掉：先收回，再写回拟稿
        await ports.gate().withdraw(scope, draft.decision_id, reason=WITHDRAW_REASON)
    async with ports.storage().unit_of_work(scope) as uow:
        await OutboundDocuments(uow.documents).put_draft(scope, edited, expected=stored.version)
        append(uow, "outbound.DraftEdited",
               DraftEdited(draft_id=edited.id, version=edited.version, by=by), edited.label)
    handle = await ports.undo().register(
        scope, command="outbound.edit_draft",
        inverse=_inverse(draft, set(changes), edited.version), summary="把对外稿改回原样")
    return CommandResult(ok=True, data={"draft_id": edited.id, "version": edited.version,
                                        "state": edited.state}, undo=handle)


async def discard_draft(ports: OutboundPorts, scope: Scope, model: BaseModel,
                        ctx: CommandContext) -> CommandResult:
    """``outbound.discard_draft``：只许主人；在等时以主人身份拒绝那件事，门后执行作废。

    Raises:
        PermissionDeniedError: 执行者不是主人本人（拒绝清单之外的双保险）。
        DraftNotFound: 没有这份拟稿。
        DraftConflict: 已发、已失败、已丢。
    """
    if not is_owner(scope):
        raise PermissionDeniedError("丢拟稿只许主人本人")
    m = as_input(DraftRef, model)
    stored = await reader(ports).draft(scope, m.draft_id)
    if stored is None:
        raise DraftNotFound(f"没有拟稿 {m.draft_id}")
    draft = stored.value
    gone = discard(draft, now=ports.clock())
    if draft.state == "pending" and draft.decision_id is not None:
        await ports.gate().resolve(scope, draft.decision_id, approved=False)
    async with ports.storage().unit_of_work(scope) as uow:
        await OutboundDocuments(uow.documents).put_draft(scope, gone, expected=stored.version)
        append(uow, "outbound.DraftDiscarded",
               DraftDiscarded(draft_id=gone.id, by="owner", decision_id=draft.decision_id),
               gone.label)
    return CommandResult(ok=True, data={"draft_id": gone.id, "state": gone.state})


__all__ = [
    "DISCARD_COMMAND",
    "DraftNotFound",
    "DraftRequest",
    "append",
    "as_input",
    "build_draft",
    "create_draft",
    "default_locale",
    "discard_draft",
    "edit_draft",
    "is_owner",
    "label_of",
    "named",
    "reader",
    "refused",
    "store_new",
]
