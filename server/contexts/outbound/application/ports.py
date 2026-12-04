"""对外上下文的端口：本上下文声明的两个协议，与处理函数共用的端口包。

- ``ChannelSenders``：连接侧的守卫发送器（真实现 ``server/contexts/connections/application/outbound.py``
  的 ``ConnectionChannels``，按结构实现，组合根接线）；本上下文不 import 连接上下文。对外目录
  ``LedgerOutboundDirectory`` 用它选哪一家、取发送端口。
- ``OutwardNameSource``：主人的对外名义设置（真实现在管家侧 ``steward/outbound/outward_name.py``）。

发送端口不过闸，只在已放行的命令处理函数里调（契约稿第 7 节）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from server.contexts.outbound.domain.draft import DraftLimits
from server.contexts.outbound.domain.signature import DEFAULT_OUTWARD_MODE
from server.kernel.connectors.outbound import ChannelNotConnected

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.outbound.domain.signature import OutwardMode
    from server.kernel.config_sections.v2_outbound import OutboundSection
    from server.kernel.connectors.outbound import (
        InviteResponder,
        InviteSender,
        MailSender,
        MessageSender,
        OutboundChannel,
        OutboundDirectory,
        Recipient,
    )
    from server.kernel.gate.ports import Gate, UndoRegistry
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)


class ChannelSenders(Protocol):
    """连接侧的发送器：每次发送先过连接的守卫（能力开着、授权有效），不过闸。

    交回 ``None`` 表示主人没连、或连了没开这种发送能力。
    """

    async def mail_sender(self, scope: Scope, *, source_id: str | None) -> MailSender | None:
        """发信器：给了 ``source_id`` 就用那一家（回复原邮件），否则先连上且开了发信的那一家。"""
        ...

    async def message_sender(self, scope: Scope) -> MessageSender | None:
        """发消息器（只有飞书）。"""
        ...

    async def invite_sender(self, scope: Scope, *, source_id: str) -> InviteSender | None:
        """发邀请器：主日历那一家。"""
        ...

    async def invite_responder(self, scope: Scope, *, source_id: str) -> InviteResponder | None:
        """回邀请器：邀请来的那一家。"""
        ...


class OrganizerLookup(Protocol):
    """按地址认人（给收到的邀请认组织者）：真实现是 ``LedgerOutboundDirectory.identify``。"""

    async def identify(self, scope: Scope, address: str) -> Recipient | None:
        """地址（邮箱或飞书 ``open_id``）是谁；认不出为 ``None``。地址不存、不记日志。"""
        ...


class OutwardNameSource(Protocol):
    """主人的对外名义设置（管家魂的 ``outward_mode``）。"""

    async def outward_mode(self, scope: Scope) -> OutwardMode:
        """这位主人现在的对外名义。"""
        ...


class ProductDefaultOutwardName:
    """管家侧的对外名义还没接上时用的：一律交回产品目标的默认。

    只在组合根收尾时发现没人交出 ``OutwardNameSource`` 才用，并在那时记一条 WARNING（不是悄悄兜底）：
    默认就是产品目标写明的「主人确认过的用主人的名义，凭长期授权的署管家」，久不回的一律注明还没确认。
    """

    async def outward_mode(self, scope: Scope) -> OutwardMode:
        """产品目标的默认对外名义。"""
        return DEFAULT_OUTWARD_MODE


@dataclass(frozen=True)
class OutboundPorts:
    """处理函数、订阅与查询共用的端口包（都在第一次用时才取）。

    Attributes:
        storage: 主人的存储（只用文档存储）。
        gate: 闸门（改在等的稿时收回、丢在等的稿时以主人身份拒绝）。
        undo: 撤回登记处（建稿、改稿的反向命令）。
        directory: 对外目录；组合根里还没有时交回 ``None``，发送按「渠道没连」处理。
        outward: 对外名义。
        profiles: 主人资料（署名的称呼、拟稿缺省语言）。
        issuer: 签发系统作用域（订阅闸门事件时用）。
        clock: 当前时间。
        settings: ``v2.outbound`` 段。
    """

    storage: Callable[[], Storage]
    gate: Callable[[], Gate]
    undo: Callable[[], UndoRegistry]
    directory: Callable[[], OutboundDirectory | None]
    outward: Callable[[], OutwardNameSource]
    profiles: Callable[[], OwnerProfiles]
    issuer: Callable[[], ScopeIssuer]
    clock: Callable[[], datetime]
    settings: OutboundSection

    def limits(self) -> DraftLimits:
        """拟稿上限（取自配置段）。"""
        return DraftLimits(max_recipients=self.settings.max_recipients,
                           body_max=self.settings.body_max_chars)

    def require_directory(self, channel: OutboundChannel) -> OutboundDirectory:
        """对外目录；没接上时抛 ``ChannelNotConnected``（发送按「没连」处理，不假装发了）。"""
        directory = self.directory()
        if directory is None:
            raise ChannelNotConnected(channel, "对外目录还没接上，发不了")
        return directory


__all__ = [
    "ChannelSenders",
    "OrganizerLookup",
    "OutboundPorts",
    "OutwardNameSource",
    "ProductDefaultOutwardName",
]
