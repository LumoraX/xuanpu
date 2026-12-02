"""授权流程：OAuth 2.0 授权码加 PKCE。

``start`` 生成一次性尝试：``state`` 只存哈希（文档 id），``code_verifier`` 进保管库，
绑定主人与浏览器 Cookie 的哈希；``complete`` 取出即删（文档与 verifier 都在换令牌之前删掉），
核对过期、来源与浏览器，不对就零次换令牌。换来令牌后，已有这家的连接就合并授权，没有就新建；
连接、正本与事件同一个事务落下。
``state``、``code``、``code_verifier``、令牌与应用 secret 不写日志，也不进异常信息。
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING

import anyio

from plugins.connections._common.oauth import InvalidGrant, pkce_pair
from server.contexts.connections.adapters.documents import OWNER_LABEL, ConnectionDocuments
from server.contexts.connections.application.apps import client_for
from server.contexts.connections.application.tokens import CLEANUP_SECONDS, vault_actor
from server.contexts.connections.domain.models import Connection, OAuthAttempt
from server.contexts.connections.domain.rules import (
    CATALOG,
    DEFAULT_KINDS,
    attempt_secret_name,
    capabilities_for,
    merge_grant,
    new_connection_id,
    primaries_after_connect,
)
from server.contexts.connections.events import ConnectionAdded, PrimaryChanged
from server.kernel.errors import InvalidRequestError, SecretMissingError
from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from plugins.connections._common.oauth import Identity, OAuthClient, TokenSet
    from server.contexts.connections.application import Clock, Provider
    from server.contexts.connections.application.apps import AppResolver
    from server.contexts.connections.application.tokens import TokenService
    from server.contexts.connections.domain.models import CapabilityKind, OAuthProvider
    from server.kernel.connectors.sources import PrimaryKind
    from server.kernel.scope import Scope
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.ports import Storage, UnitOfWork

_DOCS = ConnectionDocuments()
logger = logging.getLogger(__name__)


CODE_REJECTED = "授权码已失效或已用过，请重新连接"
"""对方拒绝换令牌（``invalid_grant``）时给主人看的话；不带对方的原话。"""


class AttemptInvalid(InvalidRequestError):  # noqa: N818 —— 名字由计划定
    """授权尝试无效：不存在、已用掉、过期、来源不符，或绑定了浏览器而 Cookie 不符。"""

    code = "oauth_attempt_invalid"


@dataclass(frozen=True)
class Completed:
    """一次授权完成：连接 id、是不是新建的、哪些类要问主人以哪一家为准。"""

    connection_id: str
    created: bool
    ask_primary: tuple[PrimaryKind, ...]


def attempt_id_of(state: str) -> str:
    """授权尝试的 id：``state`` 的 sha256 十六进制。"""
    return hashlib.sha256(state.encode("utf-8")).hexdigest()


def _ordered(provider: OAuthProvider,
             kinds: frozenset[CapabilityKind]) -> tuple[CapabilityKind, ...]:
    """按这家目录的顺序排好能力种类；不在目录里的抛 ``InvalidRequestError``。"""
    known = [kind for kind, _, _ in CATALOG[provider]]
    unknown = sorted(kinds - set(known))
    if unknown:
        raise InvalidRequestError(f"{provider} 没有这些能力：{', '.join(unknown)}")
    return tuple(k for k in known if k in kinds)


class OAuthFlow:
    """授权的发起与回调。"""

    def __init__(self, *, storage: Provider[Storage], vault: Provider[SecretVault],
                 clients: Mapping[str, OAuthClient], apps: AppResolver, tokens: TokenService,
                 clock: Clock, attempt_ttl_seconds: int) -> None:
        """注入存储与保管库（延迟取）、各家对接、平台应用、令牌服务、时钟与尝试的有效期（秒）。"""
        self._storage = storage
        self._vault = vault
        self._clients = clients
        self._apps = apps
        self._tokens = tokens
        self._clock = clock
        self._ttl = timedelta(seconds=attempt_ttl_seconds)

    # ---- 发起 ----

    async def start(self, scope: Scope, provider: OAuthProvider,
                    kinds: frozenset[CapabilityKind] | None, *, browser_hash: str | None) -> str:
        """发起一次授权，返回主人去同意的地址。

        ``kinds=None``：新连接用默认的类，已有连接（重新授权）用它已授权的类；
        给了 ``kinds`` 就再加上已授权的类（增量授权）。顺手删掉本主人过期的尝试。
        """
        client = client_for(self._clients, provider)
        app = await self._apps.app(provider)
        want = _ordered(provider, await self._wanted(scope, provider, kinds))
        state = secrets.token_urlsafe(32)
        attempt_id = attempt_id_of(state)
        verifier, challenge = pkce_pair()
        now = self._clock()
        await self._sweep(scope, now)
        await self._vault().put(scope.owner_id, attempt_secret_name(attempt_id), verifier,
                                actor=vault_actor(scope))
        attempt = OAuthAttempt(id=attempt_id, provider=provider, kinds=want,
                               browser_hash=browser_hash, created_at=now,
                               expires_at=now + self._ttl)
        async with self._storage().unit_of_work(scope) as uow:
            await _DOCS.put_attempt(uow.documents, scope, attempt, expected_version=None)
        return client.authorize_url(app, scopes=client.scopes_for(want), state=state,
                                    code_challenge=challenge)

    async def _wanted(self, scope: Scope, provider: OAuthProvider,
                      kinds: frozenset[CapabilityKind] | None) -> frozenset[CapabilityKind]:
        """这次要申请的能力：按有没有已有连接与给没给 ``kinds`` 定。"""
        found = await _DOCS.by_provider(self._storage().documents, scope, provider)
        granted = frozenset(c.kind for c in found[0].capabilities if c.granted) if found else (
            frozenset())
        if kinds is not None:
            return kinds | granted
        return granted or DEFAULT_KINDS[provider]

    async def _sweep(self, scope: Scope, now: datetime) -> None:
        """删掉本主人已过期的尝试与它们的 verifier。"""
        expired = [(a, v) for a, v in await _DOCS.attempts(self._storage().documents, scope)
                   if a.expires_at <= now]
        for attempt, version in expired:
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    await _DOCS.delete_attempt(uow.documents, scope, attempt.id,
                                               expected_version=version)
            except (VersionConflict, NotFound):
                # 并发的另一次 start 或回调已经把它删了：它确实不在了，不该让这次无关的 start 失败
                pass
            await self._vault().delete(scope.owner_id, attempt_secret_name(attempt.id))

    # ---- 回调 ----

    async def complete(self, scope: Scope, provider: OAuthProvider, *, code: str, state: str,
                       browser_hash: str | None) -> Completed:
        """回调：取出即删，核对无误才换令牌，然后建或更新连接。

        不存在、已用掉、过期、来源不符、绑定了浏览器而哈希不符一律抛 ``AttemptInvalid``，不换令牌；
        对方拒绝这个授权码（``InvalidGrant``）也抛 ``AttemptInvalid``（``CODE_REJECTED``）：尝试已经
        取出删掉，主人只能重新连接。
        """
        taken = await self._take(scope, attempt_id_of(state))
        if taken is None:
            raise AttemptInvalid("授权尝试不存在或已用掉：请重新连接")
        attempt, verifier = taken
        if not self._matches(attempt, provider, browser_hash, self._clock()):
            raise AttemptInvalid("授权尝试已过期或与这次回调不符：请重新连接")
        client = client_for(self._clients, provider)
        app = await self._apps.app(provider)
        try:
            tokens = await client.exchange_code(app, code=code, code_verifier=verifier)
        except InvalidGrant:
            # 对方说授权码失效或用过了：与尝试无效同一个处理（请主人重连），不带对方原话
            raise AttemptInvalid(CODE_REJECTED) from None
        identity = await client.identity(tokens.access_token)
        return await self._connect(scope, provider, frozenset(attempt.kinds), tokens, identity)

    async def _take(self, scope: Scope, attempt_id: str) -> tuple[OAuthAttempt, str] | None:
        """取出即删：读尝试与 verifier，把两者都删掉；没有（或被并发的回调先取走）返回 None。"""
        found = await _DOCS.attempt(self._storage().documents, scope, attempt_id)
        if found is None:
            return None
        attempt, version = found
        try:
            async with self._storage().unit_of_work(scope) as uow:
                await _DOCS.delete_attempt(uow.documents, scope, attempt_id,
                                           expected_version=version)
        except (VersionConflict, NotFound):
            return None  # 并发的另一次回调先取走了：这一次按无效处理
        vault, name = self._vault(), attempt_secret_name(attempt_id)
        try:
            verifier = await vault.get(scope.owner_id, name)
        except SecretMissingError:
            return None  # verifier 已不在（被清理）：这次尝试作废
        await vault.delete(scope.owner_id, name)
        return attempt, verifier

    @staticmethod
    def _matches(attempt: OAuthAttempt, provider: OAuthProvider, browser_hash: str | None,
                 now: datetime) -> bool:
        """没过期、来源一致；尝试绑定了浏览器时回调的哈希也要一致（定长比较）。"""
        if attempt.expires_at <= now or attempt.provider != provider:
            return False
        if attempt.browser_hash is None:
            return True
        return browser_hash is not None and hmac.compare_digest(
            attempt.browser_hash.encode("utf-8"), browser_hash.encode("utf-8"))

    async def _connect(self, scope: Scope, provider: OAuthProvider,
                       kinds: frozenset[CapabilityKind], tokens: TokenSet,
                       identity: Identity) -> Completed:
        """令牌进保管库，再在一个事务里写连接、正本与事件；新建失败时删掉刚写的令牌。"""
        found = await _DOCS.by_provider(self._storage().documents, scope, provider)
        now = self._clock()
        if found is None:
            conn = Connection(
                id=new_connection_id(), provider=provider, account=identity.account,
                owner_external_ids=identity.owner_ids, status="active",
                capabilities=capabilities_for(provider, granted=kinds, enabled=kinds),
                granted_scopes=tokens.scopes, secret_refs=(), connected_at=now, last_ok_at=now)
            version: int | None = None
        else:
            existing, version = found
            conn = replace(merge_grant(existing, kinds=kinds, scopes=tokens.scopes),
                           account=identity.account, owner_external_ids=identity.owner_ids,
                           last_ok_at=now, refresh_lease_until=None)
        conn = await self._tokens.save(scope, conn, tokens)
        try:
            async with self._storage().unit_of_work(scope) as uow:
                ask = await self._write(uow, scope, conn, version)
        except BaseException:
            if version is None:
                with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
                    await self._tokens.forget(scope, conn)
                if cleanup.cancelled_caught:
                    logger.warning("新建连接 %s 失败后删令牌超时", conn.id)
            raise
        return Completed(connection_id=conn.id, created=version is None, ask_primary=ask)

    async def _write(self, uow: UnitOfWork, scope: Scope, conn: Connection,
                     version: int | None) -> tuple[PrimaryKind, ...]:
        """事务里：写连接、按需设正本，发事件。

        ``ConnectionAdded`` 只在新建时发；自动设上的每一类发一条 ``PrimaryChanged``。
        返回要问主人的类。
        """
        await _DOCS.put_connection(uow.documents, scope, conn, expected_version=version)
        if version is None:
            uow.events.append("connections.ConnectionAdded", ConnectionAdded(
                connection_id=conn.id, provider=conn.provider).model_dump(mode="json"),
                label=OWNER_LABEL)
        current, p_version = await _DOCS.primaries(uow.documents, scope)
        new, auto, ask = primaries_after_connect(current, conn)
        if auto:
            await _DOCS.put_primaries(uow.documents, scope, new, expected_version=p_version)
        for kind in auto:
            uow.events.append("connections.PrimaryChanged", PrimaryChanged(
                kind=kind, connection_id=conn.id, previous=None).model_dump(mode="json"),
                label=OWNER_LABEL)
        return ask
