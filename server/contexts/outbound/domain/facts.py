"""拟稿 → ``GateFacts``（N1 稿第 5.3 节；契约稿第 3.1、11.4 节）：纯函数，``facts`` 钩子只多一次读拟稿。

- ``counterparty``：收件人与抄送各一个 ``Counterparty(contact_id, said_as)``（主人按号选的、没有
  称呼的，以名字代称呼）；
- ``content``：对方会看到的文字里**非空**的那些（主题、正文；邀请是标题、地点、备注），**不含署名**；
- ``deadline``：拟稿的期限，邀请取开始时间；``window``：邀请的起止；``answers``：回应的外来条目；
- ``carried_labels``：拟稿累积的标签，命令总线并进输入标签（裁定 N1-2）——外来标签的拟稿跨轮发出
  时照样走 R12、不给久不回。

回应外来条目（回邀请）时，条目本身的标签不算进来，条目里的外来文字（会议标题）一个字都不进
``content``：附言里带了标题就拒（契约稿第 3.4 节第 5 条）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.outbound.domain.invitation import answers_ref
from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import Counterparty, GateFacts

if TYPE_CHECKING:
    from server.contexts.outbound.domain.draft import DraftRecipient, OutboundDraft
    from server.contexts.outbound.domain.invitation import ReceivedInvitation, Response
    from server.kernel.connectors.outbound import OutboundChannel


def _counterparty(recipients: tuple[DraftRecipient, ...]) -> tuple[Counterparty, ...]:
    """收件人 → 对方；没有称呼的以名字代称呼。"""
    return tuple(Counterparty(r.contact_id, r.said_as or r.name) for r in recipients)


def _non_empty(*texts: str | None) -> tuple[str, ...]:
    """只留非空串（只有空白的也不放）。"""
    return tuple(t for t in texts if t is not None and t.strip())


def draft_content(d: OutboundDraft) -> tuple[str, ...]:
    """对方会看到的文字（不含署名）：邮件主题与正文；消息正文；邀请标题、地点、备注。"""
    if d.channel == "invite" and d.invite is not None:
        return _non_empty(d.invite.title, d.invite.location, d.body)
    return _non_empty(d.subject, d.body)


def draft_facts(d: OutboundDraft) -> GateFacts:
    """发送命令的事实：从拟稿算，判定 R10–R12 只看它。"""
    invite = d.invite
    window = None if invite is None else (invite.start, invite.end)
    deadline = d.deadline if d.deadline is not None else (None if invite is None
                                                          else invite.start)
    return GateFacts(counterparty=_counterparty(d.to + d.cc), content=draft_content(d),
                     window=window, deadline=deadline, answers=d.answers, draft_ref=d.id,
                     channel=d.channel, carried_labels=(d.label,))


def cancel_facts(d: OutboundDraft) -> GateFacts:
    """撤回邀请的事实：对方是参与人，没有内容（撤回只发取消）。"""
    return GateFacts(counterparty=_counterparty(d.to + d.cc), draft_ref=d.id, channel="invite",
                     carried_labels=(d.label,))


def check_sendable(d: OutboundDraft | None, channel: OutboundChannel, *, owner: bool) -> None:
    """发送前的三种拒绝（不过闸，钩子抛 ``InvalidRequestError``，契约稿第 11.4 节）。

    - 执行者不是主人本人却没带拟稿：管家对外一律先拟稿；
    - 拟稿正在发（被别的发送占住）：不再发一次；
    - 拟稿不是 ``draft``：在等的说「已经在等你定」，防止同一份稿两次进「等我」；
    - 拟稿的渠道与命令不符。
    """
    if d is None:
        if not owner:
            raise InvalidRequestError("管家对外一律先拟稿：发送要带 draft_id")
        return
    if d.channel != channel:
        raise InvalidRequestError(f"这份拟稿的渠道是 {d.channel}，不是 {channel}")
    if d.sending_key is not None:
        raise InvalidRequestError("这份拟稿正在发，不再发一次")
    if d.state == "pending":
        raise InvalidRequestError("这份已经在等你定")
    if d.state != "draft":
        raise InvalidRequestError(f"这份拟稿现在是 {d.state}，不能再发")


def _letters(text: str) -> str:
    """只留字母与数字、不分大小写：比对附言里有没有外来标题用。"""
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def invitation_facts(inv: ReceivedInvitation, *, response: Response, said_as: str,
                     note: str | None) -> GateFacts:
    """回邀请的事实：对方是认出来的组织者（认不出就没有对方）、答复、附言、``answers``。

    不带外来标签（邀请是起因不是数据）；附言只能来自主人原话或为空，带了邀请标题就拒。

    Raises:
        InvalidRequestError: 附言里有邀请标题（外来文字）。
    """
    title = _letters(inv.title)
    if note is not None and len(title) >= 2 and title in _letters(note):
        raise InvalidRequestError("附言里不能带邀请里的外来文字")
    counterparty = () if inv.organizer_id is None else (
        Counterparty(inv.organizer_id, said_as or inv.organizer_name),)
    return GateFacts(counterparty=counterparty, content=_non_empty(note), reply=response,
                     window=(inv.start, inv.end), deadline=inv.start, answers=answers_ref(inv),
                     channel="invite")


__all__ = [
    "cancel_facts",
    "check_sendable",
    "draft_content",
    "draft_facts",
    "invitation_facts",
]
