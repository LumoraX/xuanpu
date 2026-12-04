"""对外发送的事件类型（契约稿第 10.2 节）：导入本模块即登记；发出者是 N1。

载荷只放引用（拟稿号、联系人号、决定号、授权号、回执引用）与取值类字段，不放收件地址、
不放正文：地址只在连接插件与 N1 内部用来认人（契约稿第 7 节），事件日志里不留。
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 —— pydantic 运行时解析
from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.connectors.outbound import OutboundChannel  # noqa: TC001 —— 同上
from server.kernel.events.registry import event_type
from server.kernel.gate.ports import Basis  # noqa: TC001 —— 同上

__all__ = [
    "DraftCreated",
    "DraftDiscarded",
    "DraftEdited",
    "InvitationAnswered",
    "InvitationSeen",
    "InviteCancelled",
    "SendFailed",
    "Sent",
]

DraftOrigin = Literal["owner_said", "butler_drafted", "external_derived"]
"""拟稿从哪来：主人说的、管家拟的、由外来内容引出的。"""

EditedBy = Literal["owner", "butler"]
"""谁动了拟稿。"""


@event_type("outbound.DraftCreated")
class DraftCreated(BaseModel):
    """拟了一份稿（舞台：拟了一份稿 / Drafted a message）。"""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    channel: OutboundChannel
    recipient_ids: list[str]
    origin: DraftOrigin


@event_type("outbound.DraftEdited")
class DraftEdited(BaseModel):
    """改了拟稿；``version`` 是改后的版本号。"""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    version: int
    by: EditedBy


@event_type("outbound.DraftDiscarded")
class DraftDiscarded(BaseModel):
    """拟稿作废（不上舞台）；因主人拒了某件决定而作废时带 ``decision_id``。"""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    by: EditedBy
    decision_id: str | None


@event_type("outbound.Sent")
class Sent(BaseModel):
    """发出去了；``basis`` 是放行依据，``signed_as`` 是落款身份。不含地址。"""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    channel: OutboundChannel
    recipient_ids: list[str]
    decision_id: str
    basis: Basis
    grant_id: str | None
    signed_as: Literal["owner", "butler", "butler_unconfirmed"]
    receipt_ref: str | None


@event_type("outbound.SendFailed")
class SendFailed(BaseModel):
    """没发出去（``failed``），或不确定发没发出去（``unknown``，要等主人看）。"""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    channel: OutboundChannel
    decision_id: str
    outcome: Literal["failed", "unknown"]
    error_code: str


@event_type("outbound.InviteCancelled")
class InviteCancelled(BaseModel):
    """撤回了一份发出去的邀请。"""

    model_config = ConfigDict(extra="forbid")

    draft_id: str
    decision_id: str
    receipt_ref: str | None


@event_type("outbound.InvitationSeen")
class InvitationSeen(BaseModel):
    """连接看到一份别人发来的邀请（执行者是连接，不上舞台）。

    ``organizer_id`` 是经 ``OutboundDirectory`` 认出来的联系人号，认不出为 ``None``；不放组织者
    的原始地址。``my_response`` 来源不知道时为 ``None``。
    """

    model_config = ConfigDict(extra="forbid")

    invitation_id: str
    source_id: str
    start: datetime
    end: datetime
    organizer_id: str | None
    my_response: Literal["needs_action", "accepted", "declined", "tentative"] | None


@event_type("outbound.InvitationAnswered")
class InvitationAnswered(BaseModel):
    """回了一份邀请；``basis`` 是放行依据。"""

    model_config = ConfigDict(extra="forbid")

    invitation_id: str
    response: Literal["accepted", "declined", "tentative"]
    decision_id: str
    basis: Basis
    grant_id: str | None
