"""对外上下文的对外接口 ``OutboundApi``（N1 稿第 5.1 节）：给管家侧（``steward/outbound/``）用。

除了读，只有一个写：管家派的回邀请停在门前时记下判定号（``note_reply_pending``），过期扫描据此收回。

另转出管家侧要实现的协议 ``OutwardNameSource``（主人的对外名义），与 HTTP 层用的 ``DraftView`` 形状
``draft_view``、错误 ``DraftNotFound``（``GET /v2/outbound/drafts/{id}`` 按号读一份）。

管家侧只 import 本文件；建稿、改稿、发送一律经命令总线（``TurnHandle.run``），不经这里。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from server.contexts.outbound.application.commands import DraftNotFound
from server.contexts.outbound.application.ports import OutwardNameSource
from server.contexts.outbound.application.views import draft_view
from server.contexts.outbound.domain.draft import DraftRecipient, InviteSpec, OutboundDraft
from server.contexts.outbound.domain.invitation import ReceivedInvitation
from server.contexts.outbound.domain.signature import OutwardMode, SignAs

if TYPE_CHECKING:
    from server.kernel.scope import Scope


class OutboundApi(Protocol):
    """读拟稿与收到的邀请；记下在等的回邀请判定号。"""

    async def draft(self, scope: Scope, draft_id: str) -> OutboundDraft | None:
        """按号读拟稿；没有或属于别的主人交回 ``None``。"""
        ...

    async def invitation(self, scope: Scope, invitation_id: str) -> ReceivedInvitation | None:
        """按号读收到的邀请。"""
        ...

    async def waiting_invitations(self, scope: Scope, *,
                                  limit: int = 200) -> list[ReceivedInvitation]:
        """在等主人回复的邀请，开始早的在前。"""
        ...

    async def note_reply_pending(self, scope: Scope, invitation_id: str,
                                 decision_id: str) -> bool:
        """管家派的 ``respond_invite`` 交回 ``waiting`` 时调：把判定号记在邀请上。

        邀请不是这位主人的、已不在 ``needs_action`` 都不记，交回 ``False``。
        """
        ...


__all__ = [
    "DraftNotFound",
    "DraftRecipient",
    "InviteSpec",
    "OutboundApi",
    "OutboundDraft",
    "OutwardMode",
    "OutwardNameSource",
    "ReceivedInvitation",
    "SignAs",
    "draft_view",
]
