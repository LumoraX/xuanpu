"""来源目录：主人连了哪些来源、各类数据以哪一家为准；实现 ``SourceDirectory`` 端口。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.domain.rules import source_id
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.contexts.connections.application import Provider
    from server.kernel.connectors.sources import PrimaryKind, SourceKind
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

_DOCS = ConnectionDocuments()


class ConnectionDirectory:
    """按主人的连接文档回答「哪一家为准」「有哪些来源」；来源对象是全局固定的一份。"""

    def __init__(self, *, storage: Provider[Storage], sources: Mapping[str, object]) -> None:
        """注入存储（延迟取）与来源 id 到（过闸包装后的）来源对象的映射。"""
        self._storage = storage
        self._sources = sources

    async def primary(self, scope: Scope, kind: PrimaryKind) -> str | None:
        """这一类以哪一家为准；没设、或那条连接已不在就返回 None。"""
        docs = self._storage().documents
        primaries, _ = await _DOCS.primaries(docs, scope)
        conn_id = getattr(primaries, kind)
        if conn_id is None:
            return None
        found = await _DOCS.connection(docs, scope, conn_id)
        return None if found is None else source_id(found[0].provider, kind)

    async def sources(self, scope: Scope, kind: SourceKind) -> list[str]:
        """这一类打开着、没撤销的来源，按连接先后。

        needs_reauth 的也列出来：调用方会拿到 ``ReauthRequired``，不会静默少一家。
        """
        conns = await _DOCS.connections(self._storage().documents, scope)
        return [source_id(c.provider, kind) for c in conns
                if c.status != "revoked"
                and any(cap.kind == kind and cap.enabled for cap in c.capabilities)]

    def get(self, source_id: str) -> object:
        """取具体来源；不认识抛 ``NotFoundError``。"""
        found = self._sources.get(source_id)
        if found is None:
            raise NotFoundError(f"来源 {source_id} 没接上")
        return found
