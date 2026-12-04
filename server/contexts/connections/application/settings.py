"""连接设置：总览、能力开关、正本选择、搜索设置与断开。

所有改动都在一个事务里同时落文档与事件；令牌与密钥只在保管库里，总览与事件里没有密钥名、
令牌或 API 密钥。断开时先把连接标成 ``revoked``（挡住并发的刷新与重新授权留下新令牌），再撤销
对方那边的授权（出网错误不挡断开，如实记 ``revoked=False``），再删本地密钥，最后一个事务里删
连接文档、顺位正本并发事件。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

import anyio

from server.contexts.connections.adapters.documents import OWNER_LABEL, ConnectionDocuments
from server.contexts.connections.application.tokens import CLEANUP_SECONDS, vault_actor
from server.contexts.connections.domain.models import (
    Connection,
    SearchSettings,
    stamp,
)
from server.contexts.connections.domain.rules import (
    PRIMARY_KINDS,
    SEND_OFF,
    SendPolicy,
    capabilities_for,
    has_oauth_tokens,
    new_connection_id,
    primaries_after_disconnect,
    secret_name,
    with_capability,
)
from server.contexts.connections.events import (
    CapabilityToggled,
    ConnectionAdded,
    ConnectionRemoved,
    PrimaryChanged,
    SearchChanged,
)
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PlatformError,
    SecretMissingError,
)
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.connections.application import Clock, Provider
    from server.contexts.connections.application.tokens import TokenService
    from server.contexts.connections.domain.models import CapabilityKind
    from server.kernel.connectors.sources import PrimaryKind
    from server.kernel.scope import Scope
    from server.kernel.secrets import SecretVault
    from server.kernel.storage.ports import Storage, UnitOfWork

_DOCS = ConnectionDocuments()
logger = logging.getLogger(__name__)

TXN_TRIES = 3
"""事务撞版本冲突时重读重来的次数上限。"""
KEY_ACCOUNT = "搜索服务（API 密钥）"
"""搜索密钥连接给主人看的账号名。"""


class SearchSettingsInvalid(InvalidRequestError):
    """搜索设置的组合不合法：命令层转成 ``ok=False`` 与理由，不抛。"""

    code = "search_settings_invalid"


class SearchKeyMissing(SearchSettingsInvalid):  # noqa: N818 —— 与本线其他异常同一种命名
    """要用搜索密钥却没有对应的连接：先填密钥。"""

    code = "search_key_missing"


@dataclass(frozen=True)
class Disconnected:
    """一次断开的结果：哪一家、对方那边的授权有没有撤掉。"""

    provider: str
    revoked: bool


def _capability_row(cap: Any, conn: Connection, policy: SendPolicy) -> dict[str, Any]:
    """能力转总览里的一行；第二版对外段开着时多一个 ``needs_verification``（段关着逐字同第一版）。"""
    row = {"kind": cap.kind, "reads": cap.reads, "writes": cap.writes,
           "enabled": cap.enabled, "granted": cap.granted}
    if policy.active:
        row["needs_verification"] = policy.needs_verification(conn.provider, cap.kind)
    return row


def _connection_row(conn: Connection, policy: SendPolicy) -> dict[str, Any]:
    """连接转总览里的一行：不含密钥名、主人在对方的身份与令牌字段；能力按现在的目录给。"""
    return {
        "id": conn.id, "provider": conn.provider, "account": conn.account,
        "status": conn.status, "connected_at": stamp(conn.connected_at),
        "last_ok_at": None if conn.last_ok_at is None else stamp(conn.last_ok_at),
        "capabilities": [_capability_row(c, conn, policy) for c in policy.shown(conn)],
    }


class ConnectionSettings:
    """连接设置的应用服务。"""

    def __init__(self, *, storage: Provider[Storage], vault: Provider[SecretVault],
                 tokens: TokenService, clock: Clock, policy: SendPolicy = SEND_OFF) -> None:
        """注入存储与保管库（延迟取）、令牌服务、时钟与第二版发送能力的开关。"""
        self._storage = storage
        self._vault = vault
        self._tokens = tokens
        self._clock = clock
        self._policy = policy

    # ---- 读 ----

    async def overview(self, scope: Scope) -> dict[str, Any]:
        """总览：每个连接的能力、各类正本、搜索设置。"""
        docs = self._storage().documents
        conns = await _DOCS.connections(docs, scope)
        primaries, _ = await _DOCS.primaries(docs, scope)
        return {
            "connections": [_connection_row(c, self._policy) for c in conns],
            "primary": {kind: getattr(primaries, kind) for kind in PRIMARY_KINDS},
            "search": await self.search_view(scope),
        }

    async def search_view(self, scope: Scope) -> dict[str, Any]:
        """搜索设置的视图：开不开、走哪一家、搜索密钥连接的 id。"""
        docs = self._storage().documents
        settings, _ = await _DOCS.search(docs, scope)
        key = await _DOCS.by_provider(docs, scope, "search-key")
        return {"enabled": settings.enabled, "provider": settings.provider,
                "key_connection_id": None if key is None else key[0].id}

    async def search_api_key(self, scope: Scope) -> str:
        """取出搜索密钥的明文（只在发请求的那一刻用）。

        没有搜索密钥连接、或保管库里密钥缺了，抛 ``SearchUnavailable("no_provider")``。
        """
        found = await _DOCS.by_provider(self._storage().documents, scope, "search-key")
        if found is None:
            raise SearchUnavailable("no_provider")
        try:
            return await self._vault().get(scope.owner_id,
                                           secret_name(found[0].id, "apikey"))
        except SecretMissingError:
            raise SearchUnavailable("no_provider") from None

    # ---- 事务 ----

    async def _txn[T](self, scope: Scope, body: Callable[[UnitOfWork], Awaitable[T]]) -> T:
        """在一个事务里重读重写；撞版本冲突就整个事务重来（有上限）。"""
        for attempt in range(TXN_TRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    return await body(uow)
            except VersionConflict:
                if attempt == TXN_TRIES - 1:
                    raise
        raise AssertionError("不可达")  # pragma: no cover

    @staticmethod
    async def _need(uow: UnitOfWork, scope: Scope, cid: str) -> tuple[Connection, int]:
        """事务里读一个连接；这位主人名下没有就抛 ``NotFoundError``。"""
        found = await _DOCS.connection(uow.documents, scope, cid)
        if found is None:
            raise NotFoundError(f"没有这个连接：{cid}")
        return found

    # ---- 能力 ----

    async def set_capability(self, scope: Scope, connection_id: str, kind: CapabilityKind,
                             enabled: bool) -> bool:
        """开或关一类能力，返回原值。

        连接不存在抛 ``NotFoundError``；没授权的类要打开抛 ``NeedsAuthorization``；
        要等应用验证的（Google 发信）要打开抛 ``NeedsVerification``；
        这家没有这类能力抛 ``InvalidRequestError``。值变了才发 ``CapabilityToggled``。

        关掉的是日历、待办或通讯录，而这个连接正是那一类的正本：正本同事务里按断开的规则换成
        别的打开着这一类、连得最早的一家（没有就空），并发 ``PrimaryChanged``。
        限制：撤回 ``set_capability`` 只把能力重新打开，不会自动把正本换回来；
        主人要再用 ``set_primary`` 定一次。
        """
        async def body(uow: UnitOfWork) -> bool:
            """读、改、写、发事件。"""
            conn, version = await self._need(uow, scope, connection_id)
            old = next((c.enabled for c in conn.capabilities if c.kind == kind), False)
            changed = with_capability(conn, kind, enabled, policy=self._policy)
            if old != enabled:
                await _DOCS.put_connection(uow.documents, scope, changed,
                                           expected_version=version)
                uow.events.append("connections.CapabilityToggled", CapabilityToggled(
                    connection_id=connection_id, kind=kind,
                    enabled=enabled).model_dump(mode="json"), label=OWNER_LABEL)
                if old and not enabled and kind in PRIMARY_KINDS:
                    await self._hand_over_primary(uow, scope, changed, kind)
            return old
        return await self._txn(scope, body)

    @staticmethod
    async def _hand_over_primary(uow: UnitOfWork, scope: Scope, conn: Connection,
                                 kind: CapabilityKind) -> None:
        """事务里：这个连接是 ``kind`` 的正本就换给别家（打开着这类、连得最早的），或空。"""
        current, version = await _DOCS.primaries(uow.documents, scope)
        if getattr(current, kind, None) != conn.id:
            return
        heirs = sorted((c for c in await _DOCS.connections(uow.documents, scope)
                        if c.id != conn.id
                        and any(cap.kind == kind and cap.enabled for cap in c.capabilities)),
                       key=lambda c: c.connected_at)
        heir = heirs[0].id if heirs else None
        await _DOCS.put_primaries(uow.documents, scope, replace(current, **{kind: heir}),
                                  expected_version=version)
        uow.events.append("connections.PrimaryChanged", PrimaryChanged(
            kind=kind, connection_id=heir,  # type: ignore[arg-type]
            previous=conn.id).model_dump(mode="json"), label=OWNER_LABEL)

    # ---- 正本 ----

    async def set_primary(self, scope: Scope, kind: PrimaryKind,
                          connection_id: str | None) -> str | None:
        """定某一类以哪一家为正本（``None`` 为用玄圃自己的一份），返回原值。

        连接不存在抛 ``NotFoundError``；连接没有该类或没打开抛 ``InvalidRequestError``。
        """
        async def body(uow: UnitOfWork) -> str | None:
            """校验、写正本、发事件。"""
            if connection_id is not None:
                conn, _ = await self._need(uow, scope, connection_id)
                if not any(c.kind == kind and c.enabled for c in conn.capabilities):
                    raise InvalidRequestError(f"这个连接没有打开「{kind}」，不能作正本")
            current, version = await _DOCS.primaries(uow.documents, scope)
            old: str | None = getattr(current, kind)
            if old != connection_id:
                await _DOCS.put_primaries(uow.documents, scope,
                                          replace(current, **{kind: connection_id}),
                                          expected_version=version)
                uow.events.append("connections.PrimaryChanged", PrimaryChanged(
                    kind=kind, connection_id=connection_id,
                    previous=old).model_dump(mode="json"), label=OWNER_LABEL)
            return old
        return await self._txn(scope, body)

    # ---- 搜索 ----

    async def set_search(self, scope: Scope, *, enabled: bool,
                         provider: Literal["search-model", "search-key"] | None,
                         api_key: str | None) -> SearchSettings:
        """改搜索设置，返回原设置。

        给了 ``api_key`` 就建或更新搜索密钥连接（密钥进保管库）并切到它；``provider`` 为空沿用
        现在的。要用搜索密钥却没有对应连接抛 ``SearchKeyMissing``。
        """
        if api_key is not None and provider == "search-model":
            raise SearchSettingsInvalid("给了搜索密钥就不能选模型自带的搜索")
        target = "search-key" if api_key is not None else provider
        key_id: str | None = None
        created = False
        previous: str | None = None
        if api_key is not None:
            found = await _DOCS.by_provider(self._storage().documents, scope, "search-key")
            created = found is None
            key_id = new_connection_id() if found is None else found[0].id
            name = secret_name(key_id, "apikey")
            if not created:
                previous = await self._previous_key(scope, name)
            await self._vault().put(scope.owner_id, name, api_key, actor=vault_actor(scope))
        try:
            return await self._txn(scope, lambda uow: self._write_search(
                uow, scope, enabled=enabled, target=target, key_id=key_id))
        except BaseException:
            if key_id is not None:
                await self._undo_key_write(scope, key_id, previous)
            raise

    async def _previous_key(self, scope: Scope, name: str) -> str | None:
        """换密钥前读出旧值（失败时要还原）；保管库里本来就没有就是 None。"""
        try:
            return await self._vault().get(scope.owner_id, name)
        except SecretMissingError:
            return None

    async def _undo_key_write(self, scope: Scope, key_id: str, previous: str | None) -> None:
        """事务失败后还原密钥：新建的删掉，换密钥的写回旧值（屏蔽取消、限时）。"""
        name = secret_name(key_id, "apikey")
        with anyio.move_on_after(CLEANUP_SECONDS, shield=True) as cleanup:
            if previous is None:
                await self._vault().delete(scope.owner_id, name)
            else:
                await self._vault().put(scope.owner_id, name, previous,
                                        actor=vault_actor(scope))
        if cleanup.cancelled_caught:
            logger.warning("搜索密钥连接 %s 事务失败后还原密钥超时", key_id)

    async def _write_search(self, uow: UnitOfWork, scope: Scope, *, enabled: bool,
                            target: Literal["search-model", "search-key"] | None,
                            key_id: str | None) -> SearchSettings:
        """事务里：必要时建搜索密钥连接，写搜索设置并发事件。"""
        old, version = await _DOCS.search(uow.documents, scope)
        provider = target or old.provider
        existing = await _DOCS.by_provider(uow.documents, scope, "search-key")
        if key_id is not None and existing is None:
            await self._add_key_connection(uow, scope, key_id)
        elif key_id is not None and existing is not None and existing[0].id != key_id:
            raise ConflictError("搜索密钥正在被别处改动，请重试")
        elif provider == "search-key" and existing is None:
            raise SearchKeyMissing("还没有搜索密钥：请先填上密钥")
        new = SearchSettings(enabled=enabled, provider=provider)
        if new != old:
            await _DOCS.put_search(uow.documents, scope, new, expected_version=version)
            uow.events.append("connections.SearchChanged", SearchChanged(
                enabled=new.enabled, provider=new.provider).model_dump(mode="json"),
                label=OWNER_LABEL)
        return old

    async def _add_key_connection(self, uow: UnitOfWork, scope: Scope, key_id: str) -> None:
        """事务里建搜索密钥连接文档并发 ``ConnectionAdded``。"""
        kinds: frozenset[CapabilityKind] = frozenset({"search"})
        conn = Connection(
            id=key_id, provider="search-key", account=KEY_ACCOUNT, owner_external_ids=(),
            status="active", capabilities=capabilities_for("search-key", kinds, kinds),
            granted_scopes=(), secret_refs=(secret_name(key_id, "apikey"),),
            connected_at=self._clock(), last_ok_at=None)
        await _DOCS.put_connection(uow.documents, scope, conn, expected_version=None)
        await _DOCS.put_slot(uow.documents, scope, "search-key", key_id, expected_version=None)
        uow.events.append("connections.ConnectionAdded", ConnectionAdded(
            connection_id=key_id, provider="search-key").model_dump(mode="json"),
            label=OWNER_LABEL)

    # ---- 断开 ----

    async def disconnect(self, scope: Scope, connection_id: str) -> Disconnected:
        """断开一个连接。

        先在一个事务里把连接标成 ``revoked``：之后正在进行的刷新、重新授权看到这个状态（或文档已没了）
        就不再把新令牌留下，自己删掉并撤销。再撤销对方那边的授权：对方或网络的错（``PlatformError``）
        不挡断开，记 ``revoked=False``；程序错误照常上抛。然后删本地全部密钥，最后一个事务里删连接
        文档与这家的占位、顺位正本、必要时让搜索回到模型自带，并发事件。连接不存在抛 ``NotFoundError``。
        """
        conn = await self._mark_revoked(scope, connection_id)
        revoked = await self._revoke(scope, conn)
        await self._tokens.forget_all(scope, conn)

        async def body(uow: UnitOfWork) -> None:
            """删连接与占位、顺位正本、搜索回退，并发事件。"""
            current, version = await self._need(uow, scope, connection_id)
            await _DOCS.delete_connection(uow.documents, scope, connection_id,
                                          expected_version=version)
            await _DOCS.release_slot(uow.documents, scope, current.provider, connection_id)
            rest = [c for c in await _DOCS.connections(uow.documents, scope)
                    if c.id != connection_id]
            await self._reassign_primaries(uow, scope, connection_id, rest)
            if current.provider == "search-key":
                await self._search_back_to_model(uow, scope)
            uow.events.append("connections.ConnectionRemoved", ConnectionRemoved(
                connection_id=connection_id, provider=conn.provider,
                revoked=revoked).model_dump(mode="json"), label=OWNER_LABEL)
        await self._txn(scope, body)
        return Disconnected(provider=conn.provider, revoked=revoked)

    async def _mark_revoked(self, scope: Scope, connection_id: str) -> Connection:
        """事务里把连接标成 ``revoked``（已是就不动），返回标好的连接；没有抛 ``NotFoundError``。"""
        async def body(uow: UnitOfWork) -> Connection:
            """读、标、写。"""
            current, version = await self._need(uow, scope, connection_id)
            if current.status == "revoked":
                return current
            marked = replace(current, status="revoked")
            await _DOCS.put_connection(uow.documents, scope, marked, expected_version=version)
            return marked
        return await self._txn(scope, body)

    async def _revoke(self, scope: Scope, conn: Connection) -> bool:
        """撤销对方那边的授权；搜索密钥没有；对方或网络的错记警告并算没撤掉。"""
        if not has_oauth_tokens(conn):
            return False
        try:
            return await self._tokens.revoke(scope, conn)
        except PlatformError as exc:
            logger.warning("撤销连接 %s 的授权没成功（%s），本地照常断开", conn.id,
                           type(exc).__name__)
            return False

    @staticmethod
    async def _reassign_primaries(uow: UnitOfWork, scope: Scope, removed: str,
                                  rest: list[Connection]) -> None:
        """事务里：被断开的是正本的那几类换成余下一家（或空），每类发一条 ``PrimaryChanged``。"""
        current, version = await _DOCS.primaries(uow.documents, scope)
        new, changed = primaries_after_disconnect(current, removed, rest)
        if not changed:
            return
        await _DOCS.put_primaries(uow.documents, scope, new, expected_version=version)
        for kind in changed:
            uow.events.append("connections.PrimaryChanged", PrimaryChanged(
                kind=kind, connection_id=getattr(new, kind),
                previous=removed).model_dump(mode="json"), label=OWNER_LABEL)

    @staticmethod
    async def _search_back_to_model(uow: UnitOfWork, scope: Scope) -> None:
        """事务里：搜索还选着搜索密钥就退回模型自带，并发 ``SearchChanged``。"""
        old, version = await _DOCS.search(uow.documents, scope)
        if old.provider != "search-key":
            return
        new = SearchSettings(enabled=old.enabled, provider="search-model")
        await _DOCS.put_search(uow.documents, scope, new, expected_version=version)
        uow.events.append("connections.SearchChanged", SearchChanged(
            enabled=new.enabled, provider=new.provider).model_dump(mode="json"),
            label=OWNER_LABEL)

    # ---- 注销用 ----

    async def erase_secrets(self, scope: Scope) -> int:
        """删保管库里这位主人全部 ``conn-`` 开头的密钥，返回删了几个。"""
        vault = self._vault()
        names = [n for n in await vault.names(scope.owner_id) if n.startswith("conn-")]
        for name in names:
            await vault.delete(scope.owner_id, name)
        return len(names)
