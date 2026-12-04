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
    DEFAULT_KINDS,
    SEND_OFF,
    SendPolicy,
    attempt_secret_name,
    capabilities_for,
    merge_grant,
    new_connection_id,
    primaries_after_connect,
)
from server.contexts.connections.events import ConnectionAdded, PrimaryChanged
from server.kernel.errors import ConflictError, InvalidRequestError, SecretMissingError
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
DISCONNECTED_DURING = "这个连接正在断开或刚被断开，请重新连接（一直这样就先再断开一次）"
"""重新授权与断开撞在一起时给主人看的话。"""
TXN_TRIES = 3
"""写连接撞版本冲突时重读重来的次数上限。"""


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


def _ordered(provider: OAuthProvider, kinds: frozenset[CapabilityKind],
             policy: SendPolicy) -> tuple[CapabilityKind, ...]:
    """按这家（现在的）目录的顺序排好能力种类；不在目录里的抛 ``InvalidRequestError``。"""
    known = [kind for kind, _, _ in policy.catalog(provider)]
    unknown = sorted(kinds - set(known))
    if unknown:
        raise InvalidRequestError(f"{provider} 没有这些能力：{', '.join(unknown)}")
    return tuple(k for k in known if k in kinds)


class OAuthFlow:
    """授权的发起与回调。"""

    def __init__(self, *, storage: Provider[Storage], vault: Provider[SecretVault],
                 clients: Mapping[str, OAuthClient], apps: AppResolver, tokens: TokenService,
                 clock: Clock, attempt_ttl_seconds: int, policy: SendPolicy = SEND_OFF) -> None:
        """注入存储与保管库（延迟取）、各家对接、平台应用、令牌服务、时钟、尝试的有效期（秒）
        与第二版发送能力的开关。"""
        self._storage = storage
        self._vault = vault
        self._clients = clients
        self._apps = apps
        self._tokens = tokens
        self._clock = clock
        self._ttl = timedelta(seconds=attempt_ttl_seconds)
        self._policy = policy

    # ---- 发起 ----

    async def start(self, scope: Scope, provider: OAuthProvider,
                    kinds: frozenset[CapabilityKind] | None, *, browser_hash: str | None) -> str:
        """发起一次授权，返回主人去同意的地址。

        ``kinds=None``：新连接用默认的类，已有连接（重新授权）用它已授权的类；
        给了 ``kinds`` 就再加上已授权的类（增量授权）。顺手删掉本主人过期的尝试。
        要加的类里有要等应用验证的（Google 发信）抛 ``NeedsVerification``，不发起。
        """
        if kinds is not None:
            self._policy.check_openable(provider, kinds)
        client = client_for(self._clients, provider)
        app = await self._apps.app(provider)
        want = _ordered(provider, await self._wanted(scope, provider, kinds), self._policy)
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
        """这次要申请的能力：按有没有已有连接与给没给 ``kinds`` 定。

        已授权的只算现在目录里的：第二版对外段关掉后，重新授权不再申请发送能力的范围。
        """
        found = await _DOCS.by_provider(self._storage().documents, scope, provider)
        known = self._policy.kinds(provider)
        granted = frozenset(c.kind for c in found[0].capabilities
                            if c.granted and c.kind in known) if found else frozenset()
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
                logger.debug("过期的授权尝试已被并发删掉，跳过")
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
        try:
            identity = await client.identity(tokens.access_token)
        except BaseException:
            # 令牌换来了却认不出是谁：留不下，向对方撤销，不让那边留着一份没人管的授权
            with anyio.move_on_after(CLEANUP_SECONDS, shield=True):
                await self._tokens.discard(scope, provider, tokens)
            raise
        return await self._connect(scope, provider, frozenset(attempt.kinds), tokens, identity)

    async def abandon(self, scope: Scope, state: str) -> bool:
        """对方回调带着 ``error``（主人拒绝、要管理员批准……）：把这次尝试与 verifier 取出删掉。

        不换令牌、不出网；返回有没有这次尝试。没被回调的尝试过期后由下一次 ``start`` 清掉。
        """
        return await self._take(scope, attempt_id_of(state)) is not None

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
        """令牌进保管库，再在一个事务里写连接、占位、正本与事件；撞版本就重读重来（有上限）。

        新建这一次没写成：删掉按新 id 写的令牌，重读——并发的另一个回调先建好了，就合并进它。
        读到的连接正在断开（已标 ``revoked``），或合并进已有连接这一次没写成、重读发现它已被断开
        （标了 ``revoked``、删了或换了一个）：刚换来的令牌撤销、按它的 id 写过的删掉，抛
        ``AttemptInvalid``，请主人重新连接（断开没做完留下的 ``revoked`` 连接，先再断开一次）。
        """
        target: tuple[str, str] | None = None
        for _ in range(TXN_TRIES):
            found = await _DOCS.by_provider(self._storage().documents, scope, provider)
            if (target is not None and _gone_since(target, found)) or (
                    found is not None and found[0].status == "revoked"):
                # 连接在授权期间被断开，或正在断开（已标 revoked、文档还没删）：不复活它
                await self._abandon_tokens(scope, provider, None if target is None else target[0],
                                           tokens)
                raise AttemptInvalid(DISCONNECTED_DURING)
            conn, version = self._planned(found, provider, kinds, tokens, identity)
            conn = await self._tokens.save(scope, conn, tokens)
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    ask = await self._write(uow, scope, conn, version)
            except (VersionConflict, NotFound):
                if version is None:
                    await self._forget_shielded(scope, conn)
                else:
                    target = (conn.id, found[0].status if found else "active")
                continue
            except BaseException:
                if version is None:
                    await self._forget_shielded(scope, conn)
                raise
            return Completed(connection_id=conn.id, created=version is None, ask_primary=ask)
        raise ConflictError("连接一直在被别处改动，请稍后重新连接")

    def _planned(self, found: tuple[Connection, int] | None, provider: OAuthProvider,
                 kinds: frozenset[CapabilityKind], tokens: TokenSet,
                 identity: Identity) -> tuple[Connection, int | None]:
        """这一次要写的连接与版本：没有就新建（新 id），有就合并授权。"""
        now = self._clock()
        if found is None:
            return Connection(
                id=new_connection_id(), provider=provider, account=identity.account,
                owner_external_ids=identity.owner_ids, status="active",
                capabilities=capabilities_for(provider, granted=kinds, enabled=kinds,
                                              policy=self._policy),
                granted_scopes=tokens.scopes, secret_refs=(), connected_at=now,
                last_ok_at=now), None
        existing, version = found
        return replace(merge_grant(existing, kinds=kinds, scopes=tokens.scopes,
                                   policy=self._policy),
                       account=identity.account, owner_external_ids=identity.owner_ids,
                       last_ok_at=now, refresh_lease_until=None), version

    async def _forget_shielded(self, scope: Scope, conn: Connection) -> None:
        """屏蔽取消删掉这个连接名下刚写的令牌。"""
        with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
            await self._tokens.forget(scope, conn)
        if cleanup.cancelled_caught:
            logger.warning("新建连接 %s 没写成后删令牌超时", conn.id)

    async def _abandon_tokens(self, scope: Scope, provider: OAuthProvider, cid: str | None,
                              tokens: TokenSet) -> None:
        """连接在授权期间被断开：屏蔽取消，撤销刚换来的令牌，删掉按 ``cid`` 写过的密钥（写过才有）。"""
        with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
            await self._tokens.discard(scope, provider, tokens)
            if cid is not None:
                await self._tokens.forget_ids(scope, cid)
        if cleanup.cancelled_caught:
            logger.warning("连接 %s 授权期间被断开，收拾令牌超时", cid)

    async def _write(self, uow: UnitOfWork, scope: Scope, conn: Connection,
                     version: int | None) -> tuple[PrimaryKind, ...]:
        """事务里：写连接、按需设正本，发事件。

        ``ConnectionAdded`` 只在新建时发；自动设上的每一类发一条 ``PrimaryChanged``。
        返回要问主人的类。
        """
        await _DOCS.put_connection(uow.documents, scope, conn, expected_version=version)
        if version is None:
            await self._claim_slot(uow, scope, conn)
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

    @staticmethod
    async def _claim_slot(uow: UnitOfWork, scope: Scope, conn: Connection) -> None:
        """事务里占下这家的占位：没有就新建（并发的另一次新建会撞 ``VersionConflict``）；
        占着的连接已经不在了（遗留的占位）就改成这一个；还在就抛 ``VersionConflict``，回去合并。
        """
        found = await _DOCS.slot(uow.documents, scope, conn.provider)
        if found is None:
            await _DOCS.put_slot(uow.documents, scope, conn.provider, conn.id,
                                 expected_version=None)
            return
        holder, version = found
        if await _DOCS.connection(uow.documents, scope, holder) is not None:
            raise VersionConflict(f"{conn.provider} 已经有连接了")
        await _DOCS.put_slot(uow.documents, scope, conn.provider, conn.id,
                             expected_version=version)


def _gone_since(target: tuple[str, str], found: tuple[Connection, int] | None) -> bool:
    """上一次要合并进的连接是不是在这期间被断开了：删了、换了一个，或新标成 ``revoked``。"""
    cid, status = target
    if found is None or found[0].id != cid:
        return True
    return found[0].status == "revoked" and status != "revoked"
