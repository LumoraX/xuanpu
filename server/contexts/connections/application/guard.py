"""连接守卫：每次出网之前先确认连接在、这一类打开着、授权没失效；成功后顺手记「最近一次成功」。"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, cast

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.kernel.connectors.outbound import ChannelNotConnected
from server.kernel.connectors.sources import ReauthRequired, SourceNotConnected
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from server.contexts.connections.application import Clock, Provider
    from server.contexts.connections.application.tokens import TokenService
    from server.contexts.connections.domain.models import Connection, SendKind
    from server.contexts.connections.domain.models import Provider as ProviderName
    from server.kernel.connectors.outbound import OutboundChannel
    from server.kernel.connectors.sources import SourceKind
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

SEND_CHANNELS: dict[str, OutboundChannel] = {
    "mail_send": "mail", "message_send": "message", "calendar_invite": "invite"}
"""发送能力到对外渠道（``ChannelNotConnected`` 里说是哪个渠道）。"""

LAST_OK_THROTTLE = timedelta(seconds=60)
"""``last_ok_at`` 比现在早这么久以上才再写一次，免得每次调用都写文档。"""

_DOCS = ConnectionDocuments()


class ConnectionGuard:
    """出网前的检查与出网后的小记录。"""

    def __init__(self, *, storage: Provider[Storage], tokens: TokenService,
                 clock: Clock) -> None:
        """注入存储（延迟取）、令牌服务（标重新授权）与时钟。"""
        self._storage = storage
        self._tokens = tokens
        self._clock = clock

    async def check(self, scope: Scope, provider: str, kind: SourceKind) -> Connection:
        """这一家这一类能不能用；能用返回连接，不能就抛，不出网、不判定。

        没连、已撤销、或这一类没打开抛 ``SourceNotConnected(kind)``；
        授权失效（needs_reauth）抛 ``ReauthRequired``。
        """
        found = await _DOCS.by_provider(self._storage().documents, scope, cast("ProviderName", provider))
        if found is None:
            raise SourceNotConnected(kind)
        conn, _ = found
        enabled = any(c.kind == kind and c.enabled for c in conn.capabilities)
        if conn.status == "revoked" or not enabled:
            raise SourceNotConnected(kind)
        if conn.status == "needs_reauth":
            raise ReauthRequired(conn.id)
        return conn

    async def check_send(self, scope: Scope, provider: str, kind: SendKind) -> Connection:
        """这一家这种发送能力能不能用；同 ``check``，但不能用一律抛 ``ChannelNotConnected``。

        发送的处理函数把 ``ChannelNotConnected`` 记成「确定没发出去」（拟稿 ``failed``）：没连、已撤销、
        没打开、授权已失效都是这样，一个字节都还没发。授权失效的提示主人去重新授权。
        """
        channel = SEND_CHANNELS[kind]
        found = await _DOCS.by_provider(self._storage().documents, scope,
                                        cast("ProviderName", provider))
        if found is None:
            raise ChannelNotConnected(channel)
        conn, _ = found
        enabled = any(c.kind == kind and c.enabled for c in conn.capabilities)
        if conn.status == "revoked" or not enabled:
            raise ChannelNotConnected(channel)
        if conn.status == "needs_reauth":
            raise ChannelNotConnected(channel, "这个连接的授权已失效：请到「更多 › 连接」重新授权")
        return conn

    async def succeeded(self, scope: Scope, conn: Connection) -> None:
        """一次调用成功：``last_ok_at`` 比现在早 60 秒以上才写。

        版本冲突就算了：这只是给主人看的「最近一次成功」提示，别人刚改了连接
        （开关、刷新令牌）时丢一次提示无伤；这不是吞错的理由，别的错一律上抛。
        """
        now = self._clock()
        if conn.last_ok_at is not None and now - conn.last_ok_at < LAST_OK_THROTTLE:
            return
        try:
            async with self._storage().unit_of_work(scope) as uow:
                found = await _DOCS.connection(uow.documents, scope, conn.id)
                if found is None:
                    return  # 调用期间连接被断开了，没有东西可记
                current, version = found
                await _DOCS.put_connection(uow.documents, scope, replace(current, last_ok_at=now),
                                           expected_version=version)
        except VersionConflict:
            return

    async def reauth(self, scope: Scope, connection_id: str) -> None:
        """插件说授权失效：转给令牌服务标 needs_reauth 并发事件。"""
        await self._tokens.mark_needs_reauth(scope, connection_id)
