"""拟稿聚合 ``OutboundDraft``（N1 稿第 5.2 节）：字段、上限、状态机、改稿版本与标签。

管家对外一律先拟稿；拟稿只存收件人的 ``contact_id``、称呼与名字，**不存地址**（发送时再经目录取）。

状态机（不合法的迁移抛 ``DraftConflict``，HTTP 409 ``draft_conflict``）::

    draft ──发，放行──▶ sent | failed
      │  └─发，要确认──▶ pending ──批准 / 久不回办──▶ sent | failed
      │                     ├──主人拒绝、主人丢稿──▶ discarded
      │                     └──管家改稿、收回、久不回不办──▶ draft
      └──主人丢稿──▶ discarded

``pending`` 回到 ``draft`` 时，那次判定记进 ``superseded``：它即使之后被批准也不再执行这份稿。

发送处理函数调发送端口之前先 ``claim``：在拟稿上记下占住它的幂等键（按文档版本比较并设置），同一份稿
只有一路能发；占住后改不了、丢不了，直到 ``sent`` / ``failed``。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from server.kernel.connectors.outbound import OutboundChannel  # noqa: TC001 —— 公开签名里的类型
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.gate.ports import SilenceIntent  # noqa: TC001 —— 同上
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from server.contexts.outbound.domain.signature import Locale, SignAs

DraftState = Literal["draft", "pending", "sent", "failed", "discarded"]
"""拟稿的状态。"""

DraftOrigin = Literal["owner_said", "butler_drafted", "external_derived"]
"""拟稿从哪来（与 ``outbound.DraftCreated.origin`` 同值）。"""

EditedBy = Literal["owner", "butler"]
"""谁动了拟稿。"""

INVITE_MIN = timedelta(minutes=15)
"""邀请最短时长。"""

INVITE_MAX = timedelta(hours=12)
"""邀请最长时长。"""

EDITABLE_FIELDS = frozenset({"to", "cc", "subject", "body", "invite", "deadline", "locale"})
"""改稿能改的字段；渠道、回应条目、来历都改不了。"""

_MOVES: dict[DraftState, frozenset[DraftState]] = {
    "draft": frozenset({"pending", "sent", "failed", "discarded"}),
    "pending": frozenset({"sent", "failed", "discarded", "draft"}),
    "sent": frozenset(),
    "failed": frozenset(),
    "discarded": frozenset(),
}
"""合法的状态迁移。"""

_TRUST_RANK = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
"""信任从可信到不可信（与暂存文档的标签同一次序）。"""

_SENSITIVITY_RANK = {"normal": 0, "private": 1, "secret": 2}
"""敏感度从低到高。"""


class DraftConflict(ConflictError):
    """拟稿的状态或版本对不上（已发、已丢、版本不符）。"""

    code = "draft_conflict"


@dataclass(frozen=True)
class DraftRecipient:
    """拟稿里的一个收件人：不含地址。

    Attributes:
        contact_id: 目录认得的联系人号。
        said_as: 主人怎么叫他（核对「主人说的」与授权的对象用）；主人在表单里按号选的为空。
        name: 给人看的名字。
    """

    contact_id: str
    said_as: str
    name: str


@dataclass(frozen=True)
class InviteSpec:
    """邀请稿的会议：标题、起止、地点。"""

    title: str
    start: datetime
    end: datetime
    location: str | None = None


@dataclass(frozen=True)
class DraftLimits:
    """拟稿的上限（取自 ``v2.outbound`` 段；主题上限是常量）。"""

    max_recipients: int = 20
    subject_max: int = 200
    body_max: int = 20_000


@dataclass(frozen=True)
class OutboundDraft:
    """一份对外拟稿。字段见 N1 稿第 5.2 节；``superseded`` 是作废过的判定号；``sending_key`` 是占住它
    正在发的那次发送的幂等键（没在发为 ``None``）。"""

    id: str
    version: int
    channel: OutboundChannel
    to: tuple[DraftRecipient, ...]
    cc: tuple[DraftRecipient, ...]
    subject: str | None
    body: str
    invite: InviteSpec | None
    in_reply_to: str | None
    answers: str | None
    deadline: datetime | None
    locale: Locale
    origin: DraftOrigin
    source_message_id: str | None
    state: DraftState
    decision_id: str | None
    wait_until: datetime | None
    on_silence: SilenceIntent | None
    sign_as: SignAs | None
    sent_id: str | None
    label: Label
    edited_by: EditedBy | None
    created_at: datetime
    updated_at: datetime
    superseded: tuple[str, ...] = ()
    sending_key: str | None = None


def strictest(labels: Iterable[Label]) -> Label:
    """标签里最严的：最不可信的信任、最高的敏感度；隔间取第一个的。

    Raises:
        ValueError: 一个标签都没有。
    """
    items = list(labels)
    if not items:
        raise ValueError("没有标签可取")
    trust = max((lb.trust for lb in items), key=_TRUST_RANK.__getitem__)
    sensitivity = max((lb.sensitivity for lb in items), key=_SENSITIVITY_RANK.__getitem__)
    return Label(items[0].compartment, trust, sensitivity)


def sent_record_id(idempotency_key: str) -> str:
    """已发记录号：``snt_`` 加幂等键 sha256 的前 26 位（同键同号，记账与处理函数共用）。"""
    return "snt_" + hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()[:26]


def _check_recipients(d: OutboundDraft, limits: DraftLimits) -> None:
    """至少一个收件人；收件人加抄送不超上限；消息只发一个人、不抄送。"""
    if not d.to:
        raise InvalidRequestError("至少要有一个收件人")
    if len(d.to) + len(d.cc) > limits.max_recipients:
        raise InvalidRequestError(f"收件人加抄送不能超过 {limits.max_recipients} 人")
    if d.channel == "message" and (len(d.to) != 1 or d.cc):
        raise InvalidRequestError("消息一次只发给一个人，不能抄送")


def _check_text(d: OutboundDraft, limits: DraftLimits) -> None:
    """主题、正文的长度；邮件与消息的正文不能是空白。"""
    if d.subject is not None and len(d.subject) > limits.subject_max:
        raise InvalidRequestError(f"主题不能超过 {limits.subject_max} 字")
    if len(d.body) > limits.body_max:
        raise InvalidRequestError(f"正文不能超过 {limits.body_max} 字")
    if d.channel != "invite" and not d.body.strip():
        raise InvalidRequestError("正文不能是空的")


def _check_invite(d: OutboundDraft) -> None:
    """只有邀请稿带邀请；邀请要有标题、带时区的起止，时长 15 分钟到 12 小时。"""
    if d.channel != "invite":
        if d.invite is not None:
            raise InvalidRequestError("只有邀请稿才带邀请的起止")
        return
    invite = d.invite
    if invite is None:
        raise InvalidRequestError("邀请要给起止时间")
    if not invite.title.strip():
        raise InvalidRequestError("邀请要有标题（主题）")
    if invite.start.utcoffset() is None or invite.end.utcoffset() is None:
        raise InvalidRequestError("邀请的起止要带时区")
    span = invite.end - invite.start
    if span < INVITE_MIN:
        raise InvalidRequestError("邀请时长不能少于 15 分钟")
    if span > INVITE_MAX:
        raise InvalidRequestError("邀请时长不能超过 12 小时")


def check_draft(d: OutboundDraft, limits: DraftLimits) -> None:
    """拟稿的上限与形状；不合抛 ``InvalidRequestError``，说清哪一项。"""
    _check_recipients(d, limits)
    _check_text(d, limits)
    _check_invite(d)


def new_draft(*, draft_id: str, channel: OutboundChannel, to: tuple[DraftRecipient, ...],
              cc: tuple[DraftRecipient, ...], subject: str | None, body: str,
              invite: InviteSpec | None, in_reply_to: str | None, deadline: datetime | None,
              locale: Locale, origin: DraftOrigin, source_message_id: str | None, label: Label,
              now: datetime, limits: DraftLimits) -> OutboundDraft:
    """建一份新稿：版本 1、状态 ``draft``；``answers`` 等于 ``in_reply_to``。"""
    draft = OutboundDraft(
        id=draft_id, version=1, channel=channel, to=to, cc=cc, subject=subject, body=body,
        invite=invite, in_reply_to=in_reply_to, answers=in_reply_to, deadline=deadline,
        locale=locale, origin=origin, source_message_id=source_message_id, state="draft",
        decision_id=None, wait_until=None, on_silence=None, sign_as=None, sent_id=None,
        label=label, edited_by=None, created_at=now, updated_at=now)
    check_draft(draft, limits)
    return draft


def _move(d: OutboundDraft, state: DraftState, *, now: datetime, **changes: Any) -> OutboundDraft:
    """迁移状态；不合法抛 ``DraftConflict``。"""
    if state not in _MOVES[d.state]:
        raise DraftConflict(f"拟稿 {d.id} 现在是 {d.state}，不能变成 {state}")
    return replace(d, state=state, updated_at=now, **changes)


def mark_pending(d: OutboundDraft, decision_id: str, *, wait_until: datetime | None,
                 now: datetime) -> OutboundDraft:
    """停在门前等主人定：记判定号与到点时刻。"""
    return _move(d, "pending", now=now, decision_id=decision_id, wait_until=wait_until)


def set_silence(d: OutboundDraft, *, wait_until: datetime, on_silence: SilenceIntent,
                now: datetime) -> OutboundDraft:
    """在等的稿记下久不回的到点时刻与打算（不改状态）。"""
    return replace(d, wait_until=wait_until, on_silence=on_silence, updated_at=now)


def back_to_draft(d: OutboundDraft, *, now: datetime) -> OutboundDraft:
    """在等的回到 ``draft``（管家改稿、收回、久不回不办）：那次判定作废。"""
    if d.state != "pending" or d.decision_id is None:
        raise DraftConflict(f"拟稿 {d.id} 不在等主人定，回不到拟稿")
    return _move(d, "draft", now=now, decision_id=None, wait_until=None, on_silence=None,
                 superseded=(*d.superseded, d.decision_id))


def supersede(d: OutboundDraft, decision_id: str, *, now: datetime) -> OutboundDraft:
    """作废一次判定：在等的正是它就回到 ``draft``；否则只记进 ``superseded``（晚到的请求不再拉回）。"""
    if d.state == "pending" and d.decision_id == decision_id:
        return back_to_draft(d, now=now)
    if decision_id in d.superseded:
        return d
    return replace(d, updated_at=now, superseded=(*d.superseded, decision_id))


def butler_edited_since(d: OutboundDraft, version: int) -> bool:
    """过闸时是第 ``version`` 版，之后最后一次改稿是管家改的（主人没看过这一版）。"""
    return d.version > version and d.edited_by == "butler"


def _not_sending(d: OutboundDraft, what: str) -> None:
    """正在发的稿不许 ``what``；抛 ``DraftConflict``。"""
    if d.sending_key is not None:
        raise DraftConflict(f"拟稿 {d.id} 正在发，{what}")


def claim(d: OutboundDraft, key: str, *, now: datetime) -> OutboundDraft:
    """发之前占住：只有 ``draft`` / ``pending`` 且没被别的发送占住的稿能占。"""
    if d.state not in ("draft", "pending"):
        raise DraftConflict(f"拟稿 {d.id} 现在是 {d.state}，不能再发")
    _not_sending(d, "不能再发一次")
    return replace(d, sending_key=key, updated_at=now)


def discard(d: OutboundDraft, *, now: datetime) -> OutboundDraft:
    """丢稿（主人丢、主人拒绝）；正在发的丢不了。"""
    _not_sending(d, "丢不了")
    return _move(d, "discarded", now=now)


def mark_sent(d: OutboundDraft, *, sent_id: str, sign_as: SignAs, now: datetime) -> OutboundDraft:
    """发出去了：记已发记录号与署名身份。"""
    return _move(d, "sent", now=now, sent_id=sent_id, sign_as=sign_as)


def mark_failed(d: OutboundDraft, *, now: datetime) -> OutboundDraft:
    """没发出去或结果不明：都不再发这份稿。"""
    return _move(d, "failed", now=now)


def edit(d: OutboundDraft, *, expected_version: int, by: EditedBy, changes: Mapping[str, Any],
         label: Label, now: datetime, limits: DraftLimits) -> OutboundDraft:
    """改稿：版本加一，标签只增不减。

    主人改在等的稿：判定不动，批准时发最新一版。管家改在等的稿：回到 ``draft``、判定作废（调用方
    先 ``Gate.withdraw``）——主人看过的内容不会被管家悄悄换掉。

    Raises:
        DraftConflict: 版本不符，或拟稿已发、已失败、已丢。
        InvalidRequestError: 改了改不了的字段，或改出来超上限。
    """
    if d.state not in ("draft", "pending"):
        raise DraftConflict(f"拟稿 {d.id} 现在是 {d.state}，改不了")
    _not_sending(d, "改不了")
    if expected_version != d.version:
        raise DraftConflict(f"拟稿 {d.id} 的版本是 {d.version}，不是 {expected_version}")
    stray = set(changes) - EDITABLE_FIELDS
    if stray:
        raise InvalidRequestError(f"拟稿的这些字段改不了：{sorted(stray)}")
    edited = replace(d, **changes, version=d.version + 1, edited_by=by, updated_at=now,
                     label=strictest((d.label, label)))
    check_draft(edited, limits)
    if d.state == "pending" and by == "butler":
        edited = back_to_draft(edited, now=now)
    return edited


__all__ = [
    "EDITABLE_FIELDS",
    "DraftConflict",
    "DraftLimits",
    "DraftOrigin",
    "DraftRecipient",
    "DraftState",
    "EditedBy",
    "InviteSpec",
    "OutboundDraft",
    "back_to_draft",
    "butler_edited_since",
    "check_draft",
    "claim",
    "discard",
    "edit",
    "mark_failed",
    "mark_pending",
    "mark_sent",
    "new_draft",
    "sent_record_id",
    "set_silence",
    "strictest",
    "supersede",
]
