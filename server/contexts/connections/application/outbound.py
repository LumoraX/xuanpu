"""连接侧的守卫发送器：按结构实现对外上下文的 ``ChannelSenders``（N1 稿第 5.1、5.6 节）。

- 选哪一家：发消息只有飞书；发邀请、回邀请用调用方给的日历来源那一家；发信给了来源就用那一家
  （回复原邮件），否则用先连上且开了 ``mail_send`` 的那一家。没连、没开交回 ``None``。
- 每次发送先过 ``ConnectionGuard.check_send``（连接在、这种发送能力开着、授权没失效），**不过闸**：
  只在已放行的对外命令的处理函数里调，命令总线的判定就是这次的闸（契约稿第 7 节）。
- 发成了记「最近一次成功」；插件说授权失效（``ReauthRequired``）就把连接标成要重新授权，再抛
  ``ChannelNotConnected``（一个字节都没发出去，处理函数记「确定没发」）。别的异常原样上抛：
  ``SendRejected`` 是确定没发，超时、5xx 是结果不明，由处理函数分辨。

本模块是发送端口类型的 import 白名单之一（``tests/server/test_v2_wiring.py``）；不 import 对外上下文。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

import anyio

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.guard import SEND_CHANNELS
from server.contexts.connections.domain.rules import SEND_OFF, source_id
from server.kernel.connectors.outbound import ChannelNotConnected
from server.kernel.connectors.sources import ReauthRequired

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from server.contexts.connections.application import Provider
    from server.contexts.connections.application.guard import ConnectionGuard
    from server.contexts.connections.domain.models import Connection, SendKind
    from server.contexts.connections.domain.rules import SendPolicy
    from server.kernel.connectors.outbound import (
        Invitation,
        InviteResponder,
        InviteResponse,
        InviteSender,
        MailSender,
        MessageSender,
        OutboundMail,
        OutboundMessage,
        SendReceipt,
    )
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

_DOCS = ConnectionDocuments()

CLEANUP_SECONDS = 5.0
"""授权失效后屏蔽取消标连接的时限（秒）。"""


def sender_key(provider: str, kind: SendKind) -> str:
    """发送插件在映射里的键：``<provider>.<kind>``，如 ``feishu.message_send``。"""
    return f"{provider}.{kind}"


def _provider_of(source: str) -> str:
    """来源 id（``feishu.calendar``、``google.mail``）里的那一家。"""
    return source.split(".", 1)[0]


class _Guarded:
    """守卫发送器的共同部分：哪一家、哪种能力、被包的插件、守卫。"""

    def __init__(self, inner: Any, *, provider: str, kind: SendKind,
                 guard: ConnectionGuard) -> None:
        """记下被包装的插件发送器、平台、能力种类与守卫。"""
        self._inner = inner
        self._provider = provider
        self._kind: SendKind = kind
        self._guard = guard
        self.channel_id: str = inner.channel_id

    async def _run(self, scope: Scope,
                   call: Callable[[], Awaitable[SendReceipt]]) -> SendReceipt:
        """过守卫、发一次、记最近一次成功；授权失效标连接后抛 ``ChannelNotConnected``。"""
        conn = await self._guard.check_send(scope, self._provider, self._kind)
        try:
            receipt = await call()
        except ReauthRequired as exc:
            await self._mark_reauth(scope, exc.connection_id)
            raise ChannelNotConnected(
                SEND_CHANNELS[self._kind],
                "这个连接的授权已失效：请到「更多 › 连接」重新授权") from exc
        await self._remember_ok(scope, conn)
        return receipt

    async def _mark_reauth(self, scope: Scope, connection_id: str) -> None:
        """屏蔽取消、限时把连接标成要重新授权；标不上只记日志，抛出去的仍是「没连」。"""
        with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
            try:
                await self._guard.reauth(scope, connection_id)
            except Exception:
                logger.exception("把连接 %s 标成要重新授权失败", connection_id)
        if cleanup.cancelled_caught:
            logger.warning("把连接 %s 标成要重新授权超时", connection_id)

    async def _remember_ok(self, scope: Scope, conn: Connection) -> None:
        """记「最近一次成功」：只是给主人看的提示，出错记日志，不让已经发出去的变成失败。"""
        try:
            await self._guard.succeeded(scope, conn)
        except Exception:
            logger.exception("记连接 %s 的最近一次成功失败", conn.id)


class GuardedMailSender(_Guarded):
    """守卫过的发信器（实现 ``MailSender``）。"""

    async def send(self, scope: Scope, mail: OutboundMail, *,
                   idempotency_key: str) -> SendReceipt:
        """过守卫后交给插件发一封。"""
        inner: MailSender = self._inner
        return await self._run(scope, lambda: inner.send(scope, mail,
                                                         idempotency_key=idempotency_key))


class GuardedMessageSender(_Guarded):
    """守卫过的发消息器（实现 ``MessageSender``）。"""

    async def send(self, scope: Scope, message: OutboundMessage, *,
                   idempotency_key: str) -> SendReceipt:
        """过守卫后交给插件发一条。"""
        inner: MessageSender = self._inner
        return await self._run(scope, lambda: inner.send(scope, message,
                                                         idempotency_key=idempotency_key))


class GuardedInviteSender(_Guarded):
    """守卫过的发邀请器（实现 ``InviteSender``）。"""

    async def send(self, scope: Scope, invitation: Invitation, *,
                   idempotency_key: str) -> SendReceipt:
        """过守卫后交给插件发一份邀请。"""
        inner: InviteSender = self._inner
        return await self._run(scope, lambda: inner.send(scope, invitation,
                                                         idempotency_key=idempotency_key))

    async def cancel(self, scope: Scope, external_id: str, *,
                     idempotency_key: str) -> SendReceipt:
        """过守卫后交给插件撤回一份已发的邀请。"""
        inner: InviteSender = self._inner
        return await self._run(scope, lambda: inner.cancel(scope, external_id,
                                                           idempotency_key=idempotency_key))


class GuardedInviteResponder(_Guarded):
    """守卫过的回邀请器（实现 ``InviteResponder``）。"""

    async def respond(self, scope: Scope, response: InviteResponse, *,
                      idempotency_key: str) -> SendReceipt:
        """过守卫后交给插件回一次。"""
        inner: InviteResponder = self._inner
        return await self._run(scope, lambda: inner.respond(scope, response,
                                                            idempotency_key=idempotency_key))


class ConnectionChannels:
    """按主人的连接文档挑发送插件、包上守卫（按结构实现 ``ChannelSenders``）。"""

    def __init__(self, *, storage: Provider[Storage], guard: ConnectionGuard,
                 senders: Mapping[str, object], policy: SendPolicy = SEND_OFF) -> None:
        """注入存储（延迟取）、连接守卫、发送插件映射（键见 ``sender_key``）与发送能力的开关。

        ``senders`` 是组合根资源打开时才填的映射：没打开时取不到插件，抛 ``ChannelNotConnected``。
        """
        self._storage = storage
        self._guard = guard
        self._senders = senders
        self._policy = policy

    def _usable(self, conn: Connection, kind: SendKind) -> bool:
        """这个连接能不能拿来发（没撤销、这种能力开着、不是要等验证的）。

        要重新授权的也算：守卫会抛「授权已失效」，主人知道去重新授权，不会被说成「没连」。
        """
        return (conn.status != "revoked"
                and not self._policy.needs_verification(conn.provider, kind)
                and any(c.kind == kind and c.enabled for c in conn.capabilities))

    async def _pick(self, scope: Scope, kind: SendKind,
                    provider: str | None) -> str | None:
        """挑一家：给了就只看那一家，否则按连接先后取第一个能用的；都不行为 ``None``。"""
        if not self._policy.active:
            return None
        conns = await _DOCS.connections(self._storage().documents, scope)
        for conn in conns:
            if (provider is None or conn.provider == provider) and self._usable(conn, kind):
                return conn.provider
        return None

    def _plugin(self, provider: str, kind: SendKind) -> object:
        """取发送插件；资源还没打开（映射里没有）抛 ``ChannelNotConnected``。"""
        found = self._senders.get(sender_key(provider, kind))
        if found is None:
            raise ChannelNotConnected(SEND_CHANNELS[kind],
                                      f"{source_id(provider, kind)} 的发送插件还没接上")
        return found

    async def mail_sender(self, scope: Scope, *, source_id: str | None) -> MailSender | None:
        """发信器：给了 ``source_id`` 用那一家（回复原邮件），否则先连上且开了发信的那一家。"""
        provider = await self._pick(scope, "mail_send",
                                    None if source_id is None else _provider_of(source_id))
        if provider is None:
            return None
        return cast("MailSender", GuardedMailSender(
            self._plugin(provider, "mail_send"), provider=provider, kind="mail_send",
            guard=self._guard))

    async def message_sender(self, scope: Scope) -> MessageSender | None:
        """发消息器：只有飞书。"""
        provider = await self._pick(scope, "message_send", "feishu")
        if provider is None:
            return None
        return cast("MessageSender", GuardedMessageSender(
            self._plugin(provider, "message_send"), provider=provider, kind="message_send",
            guard=self._guard))

    async def invite_sender(self, scope: Scope, *, source_id: str) -> InviteSender | None:
        """发邀请器：``source_id`` 那一家（主日历）。"""
        provider = await self._pick(scope, "calendar_invite", _provider_of(source_id))
        if provider is None:
            return None
        return cast("InviteSender", GuardedInviteSender(
            self._plugin(provider, "calendar_invite"), provider=provider,
            kind="calendar_invite", guard=self._guard))

    async def invite_responder(self, scope: Scope, *, source_id: str) -> InviteResponder | None:
        """回邀请器：邀请来的那一家（``source_id``）。"""
        provider = await self._pick(scope, "calendar_invite", _provider_of(source_id))
        if provider is None:
            return None
        return cast("InviteResponder", GuardedInviteResponder(
            self._plugin(provider, "calendar_invite"), provider=provider,
            kind="calendar_invite", guard=self._guard))

