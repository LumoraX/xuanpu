"""收到的邀请（N1 稿第 5.5 节）：记录、``my_response`` 首次变成 ``needs_action`` 的判定、能不能回、过期。

邀请是外来条目：标题只存 ≤ 200 字摘要、带外来标签；组织者只存认出来的 ``contact_id`` 与名字，
不存原始地址。状态：

- ``needs_action``：在等主人回；
- ``closed``：来源说主人已回过（不是我们回的）；
- ``answered``：经本线回过（之后再扫到 ``needs_action`` 也不改，来源可能还没同步）；
- ``unknown``：经本线回过、但结果不明（超时、5xx）：可能已经回出去了，**不再回**，留给主人去日历里看；
- ``expired``：在等时日程开始了、被取消或从日历消失。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import datetime  # noqa: TC003 —— 冻结值的字段类型
from typing import Literal

from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import Basis  # noqa: TC001 —— 同上
from server.kernel.scope import Label  # noqa: TC001 —— 同上

InvitationState = Literal["needs_action", "closed", "answered", "unknown", "expired"]
"""收到的邀请的状态。"""

MyResponse = Literal["needs_action", "accepted", "declined", "tentative"]
"""来源说的主人的回复状态。"""

Response = Literal["accepted", "declined", "tentative"]
"""回邀请的答复。"""

TITLE_MAX = 200
"""标题摘要的上限。"""


@dataclass(frozen=True)
class ReceivedInvitation:
    """一份别人发来的邀请（集合 ``outbound.invitation``）。"""

    id: str
    source_id: str
    external_id: str
    title: str
    start: datetime
    end: datetime
    organizer_id: str | None
    organizer_name: str
    my_response: MyResponse | None
    state: InvitationState
    seen_needs_action: bool
    label: Label
    created_at: datetime
    updated_at: datetime
    decision_id: str | None = None
    response: Response | None = None
    answered_basis: Basis | None = None
    answered_grant_id: str | None = None


def invitation_id(source_id: str, external_id: str) -> str:
    """邀请号：``inv_`` 加（来源，外部 id）sha256 的前 26 位；同一份邀请同一个号。"""
    raw = f"{source_id}\x00{external_id}".encode()
    return "inv_" + hashlib.sha256(raw).hexdigest()[:26]


def summarize_title(title: str) -> str:
    """标题摘要：去首尾空白，至多 ``TITLE_MAX`` 字。"""
    return title.strip()[:TITLE_MAX]


def answers_ref(inv: ReceivedInvitation) -> str:
    """回应的外来条目：日程合并视图的外部引用 ``ext:<source_id>:<external_id>``（开工前收口 C5）。"""
    return f"ext:{inv.source_id}:{inv.external_id}"


def _next_state(existing: ReceivedInvitation | None,
                my_response: MyResponse | None) -> InvitationState:
    """再看一次之后的状态：回过、结果不明、过期的不变；其余跟着来源走。"""
    if existing is not None and existing.state in ("answered", "unknown", "expired"):
        return existing.state
    return "needs_action" if my_response == "needs_action" else "closed"


def observe(existing: ReceivedInvitation | None, *, source_id: str, external_id: str,
            title: str, start: datetime, end: datetime, organizer_id: str | None,
            organizer_name: str, my_response: MyResponse | None, label: Label,
            now: datetime) -> tuple[ReceivedInvitation, bool]:
    """看到一次邀请：交回新记录，与「这是不是第一次变成 needs_action」。

    第一次变成 ``needs_action`` 才发 ``InvitationSeen``；之后反复扫到不再算。
    """
    first = my_response == "needs_action" and (existing is None
                                                or not existing.seen_needs_action)
    state = _next_state(existing, my_response)
    if existing is None:
        record = ReceivedInvitation(
            id=invitation_id(source_id, external_id), source_id=source_id,
            external_id=external_id, title=summarize_title(title), start=start, end=end,
            organizer_id=organizer_id, organizer_name=organizer_name, my_response=my_response,
            state=state, seen_needs_action=my_response == "needs_action", label=label,
            created_at=now, updated_at=now)
        return record, first
    record = replace(existing, title=summarize_title(title), start=start, end=end,
                     organizer_id=organizer_id, organizer_name=organizer_name,
                     my_response=my_response, state=state, label=label, updated_at=now,
                     seen_needs_action=existing.seen_needs_action
                     or my_response == "needs_action")
    return record, first


def check_respondable(inv: ReceivedInvitation, *, now: datetime) -> None:
    """只能回在等、还没开始的邀请；否则抛 ``InvalidRequestError``。"""
    if inv.state == "unknown":
        raise InvalidRequestError("上次回复这份邀请结果不明，可能已经回出去了，不再回；请去日历里看一眼")
    if inv.state != "needs_action":
        raise InvalidRequestError("这份邀请不在等你回复")
    if inv.start <= now:
        raise InvalidRequestError("这个会已经开始了，不能再回复")


def mark_answered(inv: ReceivedInvitation, *, response: Response, basis: Basis,
                  grant_id: str | None, decision_id: str, now: datetime) -> ReceivedInvitation:
    """记下经本线回了：答复、依据、授权号、判定号。"""
    return replace(inv, state="answered", response=response, answered_basis=basis,
                   answered_grant_id=grant_id, decision_id=decision_id, updated_at=now)


def mark_unknown(inv: ReceivedInvitation, *, response: Response, decision_id: str,
                 now: datetime) -> ReceivedInvitation:
    """记下回复结果不明：答复与判定号留着，之后不再回。"""
    return replace(inv, state="unknown", response=response, decision_id=decision_id,
                   updated_at=now)


def is_expired(inv: ReceivedInvitation, *, now: datetime, gone: bool) -> bool:
    """在等的邀请算不算过期：已开始，或已被取消、从日历消失（``gone``）。"""
    return gone or inv.start <= now


def mark_expired(inv: ReceivedInvitation, *, now: datetime) -> ReceivedInvitation:
    """记过期。"""
    return replace(inv, state="expired", updated_at=now)


__all__ = [
    "TITLE_MAX",
    "InvitationState",
    "MyResponse",
    "ReceivedInvitation",
    "Response",
    "answers_ref",
    "check_respondable",
    "invitation_id",
    "is_expired",
    "mark_answered",
    "mark_expired",
    "mark_unknown",
    "observe",
    "summarize_title",
]
