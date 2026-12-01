"""令牌保管与刷新：令牌只在保管库里，文档只存密钥名；同一连接同时只有一个刷新（文档版本号做租约）。

刷新的单飞（计划取舍 10）：谁用 ``expected_version`` 把 ``refresh_lease_until`` 写进连接文档，
谁就去刷新；刷新在任何事务之外做，新令牌写进保管库后，第二次写文档放掉租约并更新
``access_expires_at``。没抢到的每 0.05 秒重读文档，等租约放掉且令牌没过期就直接用新令牌；
总共等超过租约时长，认为对方已死，可以接手。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

import anyio

from plugins.connections._common.grants import Grant
from plugins.connections._common.oauth import InvalidGrant
from server.contexts.connections.adapters.documents import OWNER_LABEL, ConnectionDocuments
from server.contexts.connections.application.apps import client_for
from server.contexts.connections.domain.rules import secret_name
from server.contexts.connections.events import ConnectionNeedsReauth
from server.kernel.connectors.sources import ReauthRequired, SourceNotConnected
from server.kernel.errors import InvalidRequestError
from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from datetime import datetime

    from plugins.connections._common.grants import GrantSource
    from plugins.connections._common.oauth import OAuthClient, TokenSet
    from server.contexts.connections.application import Clock, Provider
    from server.contexts.connections.application.apps import AppResolver
    from server.contexts.connections.domain.models import Connection, OAuthProvider
    from server.kernel.connectors.sources import SourceKind
    from server.kernel.scope import Scope
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

REFRESH_MARGIN = timedelta(seconds=60)
"""离过期不到这么久就算过期，提前刷新。"""
POLL_SECONDS = 0.05
"""没抢到租约时重读文档的间隔。"""
SETTLE_TRIES = 5
"""放租约撞上版本冲突时，在重读的文档上重试的次数上限。"""
CLEANUP_SECONDS = 5.0
"""取消或失败后屏蔽取消做清理的时限（秒）。"""

_DOCS = ConnectionDocuments()


def vault_actor(scope: Scope) -> str:
    """写保管库时记的执行者：``<种类>:<id>``。"""
    return f"{scope.actor.kind}:{scope.actor.id}"


def oauth_provider(conn: Connection) -> OAuthProvider:
    """连接的 OAuth 来源；``search-key`` 不走 OAuth，抛 ``InvalidRequestError``。"""
    if conn.provider == "google":
        return "google"
    if conn.provider == "feishu":
        return "feishu"
    raise InvalidRequestError(f"{conn.provider} 连接不走 OAuth，没有令牌可刷新或撤销")


@dataclass(frozen=True)
class _Grants:
    """某一家某一类来源的授权取法：满足 ``GrantSource``。"""

    service: TokenService
    provider: OAuthProvider
    kind: SourceKind

    async def __call__(self, scope: Scope, *, refresh: bool = False) -> Grant:
        """返回这位主人在这一家的一份有效授权。"""
        return await self.service.grant(scope, self.provider, self.kind, refresh=refresh)


class TokenService:
    """令牌：存进保管库、取出有效的、单飞刷新、失效转重新授权、撤销与遗忘。"""

    def __init__(self, *, storage: Provider[Storage], vault: Provider[SecretVault],
                 clients: Mapping[str, OAuthClient], apps: AppResolver, clock: Clock,
                 lease_seconds: float) -> None:
        """注入存储与保管库（延迟取）、各家对接、平台应用、时钟与租约时长（秒）。"""
        self._storage = storage
        self._vault = vault
        self._clients = clients
        self._apps = apps
        self._clock = clock
        self._lease = lease_seconds

    async def save(self, scope: Scope, conn: Connection, tokens: TokenSet) -> Connection:
        """写保管库（access、有就写 refresh），返回更新了过期时间与密钥名的连接。

        对方这次没给刷新令牌时，留着原来的那个。不落文档，由调用方落。
        """
        vault, owner, actor = self._vault(), scope.owner_id, vault_actor(scope)
        access, refresh = secret_name(conn.id, "access"), secret_name(conn.id, "refresh")
        await vault.put(owner, access, tokens.access_token, actor=actor)
        if tokens.refresh_token:
            await vault.put(owner, refresh, tokens.refresh_token, actor=actor)
        has_refresh = bool(tokens.refresh_token) or refresh in conn.secret_refs
        refs = (access, refresh) if has_refresh else (access,)
        expires = (None if tokens.expires_in is None
                   else self._clock() + timedelta(seconds=tokens.expires_in))
        return replace(conn, secret_refs=refs, access_expires_at=expires)

    def grant_source(self, provider: OAuthProvider, kind: SourceKind) -> GrantSource:
        """某一家某一类来源的授权取法（插件每次调用都向它要）。"""
        return _Grants(self, provider, kind)

    async def grant(self, scope: Scope, provider: OAuthProvider, kind: SourceKind, *,
                    refresh: bool = False) -> Grant:
        """一份有效授权。

        没连这家抛 ``SourceNotConnected(kind)``；不是 active 抛 ``ReauthRequired``；
        令牌过期（提前 60 秒）或 ``refresh=True`` 就单飞刷新；
        刷新遇 ``InvalidGrant`` 标 needs_reauth 后抛 ``ReauthRequired``。
        """
        found = await _DOCS.by_provider(self._storage().documents, scope, provider)
        if found is None:
            raise SourceNotConnected(kind)
        conn, _ = found
        self._require_active(conn)
        if not refresh and self._fresh(conn, self._clock()):
            return await self._cached(scope, conn)
        return await self._refreshed(scope, conn.id, kind, force=refresh)

    @staticmethod
    def _require_active(conn: Connection) -> None:
        """连接不是 active 就要主人重新授权。"""
        if conn.status != "active":
            raise ReauthRequired(conn.id)

    @staticmethod
    def _fresh(conn: Connection, now: datetime) -> bool:
        """访问令牌还能用：对方没给过期时间，或离过期还有 60 秒以上。"""
        return conn.access_expires_at is None or conn.access_expires_at - REFRESH_MARGIN > now

    @staticmethod
    def _held(conn: Connection, now: datetime) -> bool:
        """刷新租约有人持着且没到期。"""
        return conn.refresh_lease_until is not None and conn.refresh_lease_until > now

    async def _cached(self, scope: Scope, conn: Connection) -> Grant:
        """从保管库取访问令牌拼成授权。"""
        token = await self._vault().get(scope.owner_id, secret_name(conn.id, "access"))
        return Grant(connection_id=conn.id, access_token=token,
                     owner_ids=conn.owner_external_ids, account=conn.account)

    async def _refreshed(self, scope: Scope, cid: str, kind: SourceKind, *,
                         force: bool) -> Grant:
        """抢租约刷新；没抢到就等别人刷新完直接用；等太久就接手过期的租约。"""
        deadline = anyio.current_time() + self._lease
        waited = False
        while True:
            found = await _DOCS.connection(self._storage().documents, scope, cid)
            if found is None:
                raise SourceNotConnected(kind)
            conn, version = found
            self._require_active(conn)
            now = self._clock()
            held = self._held(conn, now)
            if held and anyio.current_time() < deadline:
                waited = True
                await anyio.sleep(POLL_SECONDS)
                continue
            # 别人刚刷新完（或强制刷新之外，令牌其实已经是新的）：直接用
            if not held and (waited or not force) and self._fresh(conn, now):
                return await self._cached(scope, conn)
            leased = replace(conn, refresh_lease_until=now + timedelta(seconds=self._lease))
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    version = await _DOCS.put_connection(uow.documents, scope, leased,
                                                         expected_version=version)
            except VersionConflict:
                continue  # 别人先抢到了租约：回去重读
            return await self._refresh_holding(scope, leased, version)

    async def _refresh_holding(self, scope: Scope, conn: Connection, version: int) -> Grant:
        """持着租约刷新。

        成功放租约并更新过期时间；``InvalidGrant`` 转 needs_reauth；其余失败放租约后原样上抛。
        """
        try:
            tokens = await self._call_refresh(scope, conn)
            saved = await self.save(scope, conn, tokens)
        except InvalidGrant:
            with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
                await self._to_needs_reauth(scope, conn.id, release=True)
            if cleanup.cancelled_caught:
                logger.warning("把连接 %s 标成要重新授权超时", conn.id)
            raise ReauthRequired(conn.id) from None
        except BaseException:
            with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
                await self._settle(scope, conn, version, lambda c: c)
            if cleanup.cancelled_caught:
                logger.warning("刷新失败后放连接 %s 的租约超时", conn.id)
            raise
        now = self._clock()
        await self._settle(scope, conn, version, lambda c: replace(
            c, access_expires_at=saved.access_expires_at, secret_refs=saved.secret_refs,
            last_ok_at=now))
        return Grant(connection_id=saved.id, access_token=tokens.access_token,
                     owner_ids=saved.owner_external_ids, account=saved.account)

    async def _call_refresh(self, scope: Scope, conn: Connection) -> TokenSet:
        """取刷新令牌并调对方刷新；没有刷新令牌就只能重新授权（当作 ``InvalidGrant``）。"""
        provider = oauth_provider(conn)
        name = secret_name(conn.id, "refresh")
        if name not in conn.secret_refs:
            raise InvalidGrant("没有刷新令牌")
        refresh_token = await self._vault().get(scope.owner_id, name)
        app = await self._apps.app(provider)
        return await client_for(self._clients, provider).refresh(app, refresh_token)

    async def _settle(self, scope: Scope, leased: Connection, version: int,
                      patch: Callable[[Connection], Connection]) -> None:
        """放掉自己持有的租约，同时把 ``patch`` 的改动写上。

        刷新期间别人改了这条连接（开关能力、标重新授权……）会撞版本：重读，租约还是本次写的那个，
        就在新文档上重来（有上限）；租约已不归本次（被接手）或连接已删，就不再写，记一条警告。
        """
        lease, conn = leased.refresh_lease_until, leased
        for _ in range(SETTLE_TRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    await _DOCS.put_connection(
                        uow.documents, scope, replace(patch(conn), refresh_lease_until=None),
                        expected_version=version)
                return
            except NotFound:
                break
            except VersionConflict:
                found = await _DOCS.connection(self._storage().documents, scope, leased.id)
                if found is None or found[0].refresh_lease_until != lease:
                    break
                conn, version = found
        logger.warning("放连接 %s 的刷新租约没写成：连接已删、租约已被接手或一直撞版本",
                       leased.id)

    async def mark_needs_reauth(self, scope: Scope, connection_id: str) -> None:
        """一个事务：改 status 并发 ``ConnectionNeedsReauth``；已是 needs_reauth 就不重复发。

        这位主人名下没有这个连接抛 ``NotFound``。
        """
        await self._to_needs_reauth(scope, connection_id, release=False)

    async def _to_needs_reauth(self, scope: Scope, cid: str, *, release: bool) -> None:
        """在一个事务里把连接标成 needs_reauth（可同时放租约）并发事件。"""
        async with self._storage().unit_of_work(scope) as uow:
            found = await _DOCS.connection(uow.documents, scope, cid)
            if found is None:
                raise NotFound(f"没有这个连接：{cid}")
            conn, version = found
            if conn.status == "needs_reauth" and not release:
                return
            new_status: Literal["needs_reauth"] = "needs_reauth"
            changed = replace(conn, status=new_status,
                              refresh_lease_until=None if release else conn.refresh_lease_until)
            await _DOCS.put_connection(uow.documents, scope, changed, expected_version=version)
            if conn.status != "needs_reauth":
                uow.events.append("connections.ConnectionNeedsReauth", ConnectionNeedsReauth(
                    connection_id=cid, provider=conn.provider).model_dump(mode="json"),
                    label=OWNER_LABEL)

    async def revoke(self, scope: Scope, conn: Connection) -> bool:
        """撤销对方那边的授权：有刷新令牌撤它，否则撤访问令牌；对方没有接口返回 False。

        出网错误往上抛；连接里一个令牌都没有返回 False。
        """
        refresh, access = secret_name(conn.id, "refresh"), secret_name(conn.id, "access")
        name = refresh if refresh in conn.secret_refs else access
        if name not in conn.secret_refs:
            return False
        provider = oauth_provider(conn)
        token = await self._vault().get(scope.owner_id, name)
        app = await self._apps.app(provider)
        return await client_for(self._clients, provider).revoke(app, token)

    async def forget(self, scope: Scope, conn: Connection) -> None:
        """删掉 ``conn.secret_refs`` 里的全部密钥。"""
        vault = self._vault()
        for name in conn.secret_refs:
            await vault.delete(scope.owner_id, name)

