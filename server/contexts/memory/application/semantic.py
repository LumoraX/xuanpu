"""语义检索与 ``semantic_mode``（N5 设计稿 5.6）。

``semantic`` 是混合检索：文字部分永远做（整句、再切成至多 8 个关键词逐个 ``find``）；向量部分只在
``semantic_mode == "vector"`` 时做（查询文字以 ``INDEXING`` 向量化、余弦不低于阈值）；两部分按倒数排名
融合（k=60），再逐条对账本复核在用与隔间，取前 ``limit``。某一次向量化超时或出错，那次只用文字部分，
记 WARNING 并计数，结果里如实说这次用的是哪一种。
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import anyio

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION
from server.contexts.memory.domain.mentions import keywords
from server.contexts.memory.domain.model import to_api
from server.kernel.errors import PlatformError
from server.kernel.models.ports import EMBED_MAX_CHARS, UsagePurpose

if TYPE_CHECKING:
    from server.contexts.memory.adapters.map_docs import MapDocs, VectorState
    from server.contexts.memory.api import Assertion
    from server.contexts.memory.application import Provider
    from server.contexts.memory.application.ledger import Ledger
    from server.kernel.models.ports import Embedder, UsageBudget
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage
    from server.kernel.storage.vector import VectorIndex

logger = logging.getLogger(__name__)

__all__ = ["FALLBACKS", "RRF_K", "SemanticSearch", "VectorDeps", "owner_tag"]

RRF_K = 60
"""倒数排名融合的 k。"""
NEAR_FULL = 0.9
"""合格断言达到上限的这一比例时状态说 ``near_full``（2 万条的 1.8 万）。"""
FALLBACKS: Counter[str] = Counter()
"""``memory_semantic_fallback_total{reason}``：某一次向量部分没做成、退回文字的次数（进程内）。"""

Mode = Literal["vector", "text"]


@dataclass(frozen=True)
class VectorDeps:
    """语义索引要的端口与参数（``v2.relation_map`` 段）。"""

    index: Provider[VectorIndex]
    embedder: Provider[Embedder]
    budget: Provider[UsageBudget]
    max_rows: int = 20_000
    min_score: float = 0.30
    embed_timeout_seconds: float = 2.5
    batches_per_run: int = 10


def owner_tag(owner_id: str) -> str:
    """日志里的主人：只放 id 的哈希前 12 位。"""
    return hashlib.sha256(owner_id.encode()).hexdigest()[:12]


def _fuse(rankings: list[list[str]]) -> list[str]:
    """倒数排名融合：每个列表里第 r 名得 1/(k+r)，加总后从高到低，同分按 id。"""
    score: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for r, item in enumerate(ranking, start=1):
            score[item] += 1.0 / (RRF_K + r)
    return sorted(score, key=lambda i: (-score[i], i))


class SemanticSearch:
    """语义检索、``semantic_mode`` 与状态。"""

    def __init__(self, *, storage: Provider[Storage], ledger: Ledger, maps: MapDocs,
                 deps: VectorDeps) -> None:
        """注入存储、账本（文字部分）、投影文档与向量端口。"""
        self._storage = storage
        self._ledger = ledger
        self._maps = maps
        self.deps = deps
        self._docs = MemoryDocuments()

    async def _state(self, scope: Scope) -> VectorState | None:
        """索引状态文档。"""
        return await self._maps.state(self._storage().documents, scope)

    async def mode(self, scope: Scope) -> Mode:
        """可用、索引就绪且模型一致、预算放行 ``INDEXING`` 时为 ``vector``，其余 ``text``。"""
        return "vector" if await self._reason(scope) == "ready" else "text"

    async def _reason(self, scope: Scope) -> str:
        """现在为什么是（或不是）向量：ready、building、unavailable、budget、full。"""
        embedder = self.deps.embedder()
        if not await embedder.available(scope):
            return "unavailable"
        state = await self._state(scope)
        model = await embedder.model(scope)
        if state is None or state.model != model:
            return "building"
        if state.status != "ready":
            return state.status
        verdict = await self.deps.budget().admit(scope, UsagePurpose.INDEXING)
        return "ready" if verdict.allowed else "budget"

    async def status(self, scope: Scope) -> dict[str, Any]:
        """``memory.semantic_status`` 的结果（契约稿第 13.1 节）。"""
        reason = await self._reason(scope)
        state = await self._state(scope)
        eligible = 0 if state is None else state.eligible
        if reason == "ready" and eligible >= NEAR_FULL * self.deps.max_rows:
            reason = "near_full"
        return {"mode": "vector" if reason in ("ready", "near_full") else "text",
                "reason": reason, "model": None if state is None else state.model,
                "eligible": eligible, "indexed": 0 if state is None else state.indexed,
                "max_rows": self.deps.max_rows}

    async def search(self, scope: Scope, text: str, *, limit: int) -> tuple[list[Assertion], Mode]:
        """混合检索；交回结果与这一次实际用的方式。"""
        rankings = await self._text_rankings(scope, text, limit)
        used: Mode = "text"
        if await self.mode(scope) == "vector":
            hits = await self._vector_ranking(scope, text, limit)
            if hits is not None:
                rankings.append(hits)
                used = "vector"
        out: list[Assertion] = []
        store = self._storage().documents
        for assertion_id in _fuse(rankings):
            found = await self._docs.assertion(store, scope, assertion_id)
            # 兜底复核：只留在用的、与作用域同一隔间的（向量与检索都是派生数据）
            if found is None or found[0].state != "active" \
                    or found[0].current.label.compartment != scope.compartment:
                continue
            out.append(to_api(found[0]))
            if len(out) >= limit:
                break
        return out, used

    async def _text_rankings(self, scope: Scope, text: str, limit: int) -> list[list[str]]:
        """文字部分：整句一份，再按关键词命中数一份。"""
        whole = [a.id for a in await self._ledger.find(scope, text=text, limit=limit * 3)]
        counts: Counter[str] = Counter()
        for word in keywords(text):
            for a in await self._ledger.find(scope, text=word, limit=limit * 3):
                counts[a.id] += 1
        by_words = sorted(counts, key=lambda i: (-counts[i], i))
        return [r for r in (whole, by_words) if r]

    async def _vector_ranking(self, scope: Scope, text: str, limit: int) -> list[str] | None:
        """向量部分；超时或出错交回 None（这一次只用文字），记 WARNING 并计数。"""
        deps = self.deps
        state = await self._state(scope)
        if state is None or state.model is None:
            return None
        try:
            with anyio.fail_after(deps.embed_timeout_seconds):
                (vector,) = await deps.embedder().embed(scope, [text[:EMBED_MAX_CHARS]],
                                                        purpose=UsagePurpose.INDEXING)
            hits = await deps.index().search(scope, NS_ASSERTION, vector, model=state.model,
                                             limit=3 * limit)
        except (TimeoutError, PlatformError) as exc:
            reason = "timeout" if isinstance(exc, TimeoutError) else exc.code
            FALLBACKS[reason] += 1
            logger.warning("语义检索这次退回文字：owner=%s reason=%s", owner_tag(scope.owner_id),
                           reason)
            return None
        return [h.id for h in hits if h.score >= deps.min_score]
