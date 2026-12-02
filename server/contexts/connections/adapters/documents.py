"""连接文档的读写：连接、正本、搜索设置、授权尝试、每家占位五个集合；写只经调用方给的事务。

占位（``connections.slot``，id 是来源名）保证一位主人每家最多一个连接：新建连接时同一个事务里以
``expected_version=None`` 写占位，两个并发的回调只有一个写得进去。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.connections.domain.models import (
    Connection,
    OAuthAttempt,
    Primaries,
    Provider,
    SearchSettings,
)
from server.kernel.scope import OWNER_LABEL, Compartment, Label

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore

__all__ = ["ATTEMPTS", "ATTEMPT_LABEL", "CONNECTIONS", "OWNER_LABEL", "PRIMARY", "SEARCH", "SLOTS",
           "ConnectionDocuments"]

CONNECTIONS = "connections.connection"
PRIMARY = "connections.primary"
SEARCH = "connections.search"
ATTEMPTS = "connections.oauth_attempt"
SLOTS = "connections.slot"

PRIMARY_ID = "primary"
SEARCH_ID = "search"

ATTEMPT_LABEL = Label(Compartment.private(), "owner", "secret")
"""授权尝试的标签：私人、主人自己的、保密。"""

_PAGE = 200


async def _all(store: DocumentStore, scope: Scope, collection: str, *,
               order_by: str) -> list[Document]:
    """取一个集合的全部文档，翻完所有页。"""
    out: list[Document] = []
    after: str | None = None
    while True:
        page = await store.query(scope, collection, order_by=order_by, limit=_PAGE, after=after)
        out.extend(page.items)
        if page.next_after is None:
            return out
        after = page.next_after


class ConnectionDocuments:
    """连接上下文五个集合的读写（无状态）。"""

    async def connection(self, docs: DocumentStore, scope: Scope,
                         cid: str) -> tuple[Connection, int] | None:
        """按 id 读一个连接与它的版本；没有返回 None。"""
        doc = await docs.get(scope, CONNECTIONS, cid)
        return None if doc is None else (Connection.from_body(doc.body, id=doc.id), doc.version)

    async def by_provider(self, docs: DocumentStore, scope: Scope,
                          provider: Provider) -> tuple[Connection, int] | None:
        """读这家的连接（每家最多一个）；没有返回 None。"""
        page = await docs.query(scope, CONNECTIONS, where={"provider": provider}, limit=1)
        if not page.items:
            return None
        doc = page.items[0]
        return Connection.from_body(doc.body, id=doc.id), doc.version

    async def connections(self, docs: DocumentStore, scope: Scope) -> list[Connection]:
        """全部连接，按 ``connected_at`` 升序。"""
        found = await _all(docs, scope, CONNECTIONS, order_by="connected_at")
        return [Connection.from_body(d.body, id=d.id) for d in found]

    async def put_connection(self, docs: DocumentStore, scope: Scope, conn: Connection, *,
                             expected_version: int | None) -> int:
        """新建（``None``）或按版本改写一个连接，返回新版本。"""
        doc = await docs.put(scope, CONNECTIONS, conn.id, conn.to_body(),
                             label=OWNER_LABEL, expected_version=expected_version)
        return doc.version

    async def delete_connection(self, docs: DocumentStore, scope: Scope, cid: str, *,
                                expected_version: int) -> None:
        """按版本删一个连接。"""
        await docs.delete(scope, CONNECTIONS, cid, expected_version=expected_version)

    async def primaries(self, docs: DocumentStore, scope: Scope) -> tuple[Primaries, int | None]:
        """读正本；没有文档返回全空与 ``None``。"""
        doc = await docs.get(scope, PRIMARY, PRIMARY_ID)
        return (Primaries(), None) if doc is None else (Primaries.from_body(doc.body), doc.version)

    async def put_primaries(self, docs: DocumentStore, scope: Scope, p: Primaries, *,
                            expected_version: int | None) -> int:
        """新建或按版本改写正本，返回新版本。"""
        doc = await docs.put(scope, PRIMARY, PRIMARY_ID, p.to_body(),
                             label=OWNER_LABEL, expected_version=expected_version)
        return doc.version

    async def search(self, docs: DocumentStore, scope: Scope) -> tuple[SearchSettings, int | None]:
        """读搜索设置；没有文档返回默认与 ``None``。"""
        doc = await docs.get(scope, SEARCH, SEARCH_ID)
        if doc is None:
            return SearchSettings(), None
        return SearchSettings.from_body(doc.body), doc.version

    async def put_search(self, docs: DocumentStore, scope: Scope, s: SearchSettings, *,
                         expected_version: int | None) -> int:
        """新建或按版本改写搜索设置，返回新版本。"""
        doc = await docs.put(scope, SEARCH, SEARCH_ID, s.to_body(),
                             label=OWNER_LABEL, expected_version=expected_version)
        return doc.version

    async def attempt(self, docs: DocumentStore, scope: Scope,
                      attempt_id: str) -> tuple[OAuthAttempt, int] | None:
        """读一次授权尝试与它的版本；没有返回 None。"""
        doc = await docs.get(scope, ATTEMPTS, attempt_id)
        return None if doc is None else (OAuthAttempt.from_body(doc.body, id=doc.id), doc.version)

    async def put_attempt(self, docs: DocumentStore, scope: Scope, a: OAuthAttempt, *,
                          expected_version: int | None) -> int:
        """新建或按版本改写一次授权尝试，返回新版本。"""
        doc = await docs.put(scope, ATTEMPTS, a.id, a.to_body(),
                             label=ATTEMPT_LABEL, expected_version=expected_version)
        return doc.version

    async def delete_attempt(self, docs: DocumentStore, scope: Scope, attempt_id: str, *,
                             expected_version: int) -> None:
        """按版本删一次授权尝试（用掉或过期清理）。"""
        await docs.delete(scope, ATTEMPTS, attempt_id, expected_version=expected_version)

    async def attempts(self, docs: DocumentStore, scope: Scope) -> list[tuple[OAuthAttempt, int]]:
        """全部授权尝试（连版本），按 ``created_at`` 升序。"""
        found = await _all(docs, scope, ATTEMPTS, order_by="created_at")
        return [(OAuthAttempt.from_body(d.body, id=d.id), d.version) for d in found]

    async def slot(self, docs: DocumentStore, scope: Scope,
                   provider: Provider) -> tuple[str, int] | None:
        """这家的占位：占着它的连接 id 与版本；没有返回 None。"""
        doc = await docs.get(scope, SLOTS, provider)
        return None if doc is None else (str(doc.body["connection_id"]), doc.version)

    async def put_slot(self, docs: DocumentStore, scope: Scope, provider: Provider, cid: str, *,
                       expected_version: int | None) -> None:
        """占下（``None`` 表示新建，已有就撞 ``VersionConflict``）或按版本改占位。"""
        await docs.put(scope, SLOTS, provider, {"connection_id": cid}, label=OWNER_LABEL,
                       expected_version=expected_version)

    async def release_slot(self, docs: DocumentStore, scope: Scope, provider: Provider,
                           cid: str) -> None:
        """这家的占位还是这个连接的就删掉；没有或已归别的连接不动。"""
        found = await self.slot(docs, scope, provider)
        if found is not None and found[0] == cid:
            await docs.delete(scope, SLOTS, provider, expected_version=found[1])
