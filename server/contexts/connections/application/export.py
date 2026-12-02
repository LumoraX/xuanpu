"""连接的导出与注销（``Exportable``）。

导出只有连接清单与设置（哪一家、哪些能力、正本与搜索选择），没有令牌、密钥名或 API 密钥。
注销：每个 OAuth 连接先过闸、再向对方撤销授权、再记结果；然后删保管库里这位主人全部
``conn-`` 密钥与本线四个集合的全部文档（一个事务）。注销不发事件（事件日志由文档导出线一并删）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Literal

import anyio

from server.contexts.connections.adapters.documents import (
    ATTEMPTS,
    CONNECTIONS,
    PRIMARY,
    SEARCH,
    SLOTS,
    ConnectionDocuments,
)
from server.contexts.connections.domain.rules import has_oauth_tokens
from server.kernel.errors import PlatformError
from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from server.contexts.connections.application import Provider
    from server.contexts.connections.application.settings import ConnectionSettings
    from server.contexts.connections.application.tokens import TokenService
    from server.contexts.connections.domain.models import Connection
    from server.kernel.export import ExportSink
    from server.kernel.gate.ports import Gate
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage

_DOCS = ConnectionDocuments()
logger = logging.getLogger(__name__)

_COLLECTIONS = (CONNECTIONS, PRIMARY, SEARCH, ATTEMPTS, SLOTS)
_PAGE = 200


class ConnectionsExportable:
    """连接线的导出与注销。"""

    name = "connections"

    def __init__(self, *, storage: Provider[Storage], tokens: TokenService,
                 gate: Provider[Gate], settings: ConnectionSettings) -> None:
        """注入存储与闸门（延迟取）、令牌服务与设置服务。"""
        self._storage = storage
        self._tokens = tokens
        self._gate = gate
        self._settings = settings

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """写 ``connections/connections.jsonl`` 与 ``connections/settings.jsonl``。"""
        overview = await self._settings.overview(scope)
        sink.write_jsonl(f"{self.name}/connections", overview["connections"])
        rows: list[dict[str, Any]] = [
            {"kind": "primary", **overview["primary"]},
            {"kind": "search", **overview["search"]},
        ]
        sink.write_jsonl(f"{self.name}/settings", rows)

    async def erase(self, scope: Scope) -> None:
        """撤销各家授权（先过闸），再删本线全部文档与密钥；可以重跑。"""
        for conn in await _DOCS.connections(self._storage().documents, scope):
            if has_oauth_tokens(conn):
                await self._revoke_gated(scope, conn)
        await self._erase_documents(scope)
        await self._settings.erase_secrets(scope)

    async def _revoke_gated(self, scope: Scope, conn: Connection) -> None:
        """一个连接：过闸、撤销、记结果。

        闸门不放行就不向对方撤销（本地数据照删，这是注销的底线，不让闸门拦住主人带走自己的
        数据），记一条警告；对方或网络的错、对方没撤成（含飞书没有撤销接口）记 ``failed`` 后继续；
        程序错误记 ``unknown`` 后上抛。
        """
        gate = self._gate()
        decision = await gate.decide(GateRequest(
            scope=scope, effect=EffectClass.OWNER_DOMAIN,
            action=f"connections.{conn.provider}.erase", target="self",
            input_labels=(OWNER_LABEL,), origin=Origin.OWNER_SAID,
            summary=f"注销时撤销 {conn.provider} 的授权", change="delete"))
        if decision.verdict != "allow":
            logger.warning("注销时闸门没放行撤销 %s 的授权（%s），只删本地", conn.provider,
                           decision.verdict)
            return
        try:
            revoked = await self._tokens.revoke(scope, conn)
        except PlatformError as exc:
            logger.warning("注销时撤销 %s 的授权没成功（%s）", conn.provider, type(exc).__name__)
            await gate.record(scope, decision.decision_id, outcome="failed", receipt_ref=None)
            return
        except BaseException:
            with anyio.CancelScope(shield=True):
                await gate.record(scope, decision.decision_id, outcome="unknown",
                                  receipt_ref=None)
            raise
        # 对方没有撤销接口（飞书）或拒绝了撤销：没撤成就如实记 failed，不冒充办成
        outcome: Literal["done", "failed"] = "done" if revoked else "failed"
        if not revoked:
            logger.warning("注销时 %s 的授权没有在对方那边撤掉，只删本地", conn.provider)
        await gate.record(scope, decision.decision_id, outcome=outcome, receipt_ref=None)

    async def _erase_documents(self, scope: Scope) -> None:
        """一个事务删五个集合的全部文档。"""
        store = self._storage()
        async with store.unit_of_work(scope) as uow:
            for collection in _COLLECTIONS:
                for doc_id, version in await self._ids(store.documents, scope, collection):
                    await uow.documents.delete(scope, collection, doc_id,
                                               expected_version=version)

    @staticmethod
    async def _ids(docs: DocumentStore, scope: Scope,
                   collection: str) -> list[tuple[str, int]]:
        """一个集合全部文档的（id，版本），翻完所有页。"""
        out: list[tuple[str, int]] = []
        after: str | None = None
        while True:
            page = await docs.query(scope, collection, limit=_PAGE, after=after)
            out.extend((d.id, d.version) for d in page.items)
            if page.next_after is None:
                return out
            after = page.next_after
