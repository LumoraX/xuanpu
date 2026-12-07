"""组合模块 ``federation``：第 4 波 O1（签名身份与互联）；段关着时什么都不登记。

段开关是 ``v3.federation.enabled``，生效还要第一、二、三版总开关都开着（``Composer.v3_active``）。
生效时：
- 交出四个真实现端口：``FederationIdentity``、``FederationOutbox``、``FederationInbox``、
  ``MembershipRegistry``（若其中任一端口已被测试经 ``overrides`` 交出，则整段让位不另建）；
- 登记三条命令（``federation.issue_invite`` / ``accept_invite`` / ``leave``）与两条查询
  （``federation.bindings`` / ``invites``）；
- 登记 ``FederationExportable``（明文导出不含私钥，注销时尽力通知对端并删私钥）；
- 登记传输客户端关闭资源与后台投递/过期 ``nonce`` 清扫工作者 ``federation.outbox``。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.kernel.federation import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.kernel.federation.commands import FederationCommands, command_specs, query_specs
from server.kernel.federation.exportable import FederationExportable
from server.kernel.federation.identity_service import VaultFederationIdentity
from server.kernel.federation.inbox import VerifiedInbox
from server.kernel.federation.membership import DocumentMembershipRegistry
from server.kernel.federation.outbox import ReliableOutbox
from server.kernel.federation.ports import (
    FederationIdentity,
    FederationInbox,
    FederationOutbox,
    MembershipRegistry,
)
from server.kernel.federation.transport import (
    HttpsTransport,
    LoopbackTransport,
    RouterTransport,
)
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.scope import OwnerId, ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from server.composition import Composer
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.v3_federation import FederationSection

logger = logging.getLogger(__name__)

_PORTS = (FederationIdentity, FederationOutbox, FederationInbox, MembershipRegistry)


def _public_url_of(composer: Composer) -> str | None:
    """安全读取服务端 ``public_url``；测试组合根未附完整配置时交回 ``None``。"""
    try:
        return composer.server.public_url
    except RuntimeError:
        return None


def _endpoint_builder(public_url: str | None) -> Callable[[OwnerId], str]:
    """按是否配置 ``public_url`` 决定公开 ``PeerNode.endpoint`` 格式。"""
    if public_url:
        base = public_url.rstrip("/")
        return lambda _owner_id: f"{base}/v2/federation/inbox"
    return lambda owner_id: f"loopback://{owner_id}"


def compose(composer: Composer) -> None:
    """第 4 波 O1 的组合模块；段关着或端口被覆盖时什么都不登记。"""
    if not composer.v3_active("federation"):
        return
    taken = composer.ports()
    if any(port in taken for port in _PORTS):
        logger.info("互联端口已被覆盖交出，federation 段不另登记")
        return

    section = cast("FederationSection", composer.v3_section("federation"))
    storage = composer.require(Storage)
    vault = composer.require(SecretVault)
    profiles = composer.require(OwnerProfiles)
    issuer = composer.require(ScopeIssuer)
    now = clock_of(composer)

    identity = VaultFederationIdentity(
        storage=storage.get,
        vault=vault.get,
        profiles=profiles.get,
        issuer=issuer.get,
        endpoint_for=_endpoint_builder(_public_url_of(composer)),
    )
    inbox = VerifiedInbox(
        storage=storage.get,
        identity=lambda: identity,
        issuer=issuer.get,
        clock=now,
        replay_window_seconds=section.replay_window_seconds,
    )
    https = HttpsTransport(allow_http_loopback_only=section.allow_http_loopback_only)
    transport = RouterTransport(
        loopback=LoopbackTransport(inbox.receive_raw),
        https=https,
        identity=lambda: identity,
    )
    outbox = ReliableOutbox(
        storage=storage.get,
        identity=lambda: identity,
        transport=lambda: transport,
        issuer=issuer.get,
        clock=now,
        max_retries=section.outbox_max_retries,
        inbox=lambda: inbox,
    )
    registry = DocumentMembershipRegistry(
        storage=storage.get,
        identity=lambda: identity,
        outbox=lambda: outbox,
        profiles=profiles.get,
        issuer=issuer.get,
        clock=now,
        default_invite_ttl_hours=section.invite_ttl_hours,
    )

    composer.provide(FederationIdentity, identity)
    composer.provide(FederationOutbox, outbox)
    composer.provide(FederationInbox, inbox)
    composer.provide(MembershipRegistry, registry)

    commands = FederationCommands(lambda: registry)
    for spec in command_specs(commands):
        composer.register_command(spec)
    for query in query_specs(commands):
        composer.register_query(query)

    composer.register_exportable(
        FederationExportable(
            registry=lambda: registry, vault=vault.get, identity=lambda: identity,
        ),
    )

    @asynccontextmanager
    async def hold_transport(_: ServerConfig) -> AsyncIterator[None]:
        """停机时关闭跨机 HTTPS 客户端连接池。"""
        try:
            yield
        finally:
            await transport.aclose()

    composer.add_resource("federation.transport", hold_transport)
    composer.add_worker("federation.outbox", outbox.run_worker)
