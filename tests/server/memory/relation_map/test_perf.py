"""关系版图的性能目标（N5 设计稿 5.5 表、6.1 第 13 条）：测试机上 SQLite，p95。

只在 ``XUANPU_TEST_PERF=on`` 时跑（``-m perf``），不进默认 CI：数字依赖机器。
"""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

from server.contexts.memory.adapters.index import NS_ASSERTION
from server.contexts.memory.adapters.map_docs import MapDocs
from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.memory.application.semantic import VectorDeps
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.domain.relations import Edge
from server.contexts.steward.mapping.extension import RelationMapExtension
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.sqlite import SqliteStorage
from server.kernel.storage.vector_cache import MatrixCache
from server.kernel.storage.vector_sqlite import SqliteVectorIndex
from tests.fakes.models import FakeBudget, FakeEmbedder
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable
    from pathlib import Path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(
    os.environ.get("XUANPU_TEST_PERF") != "on", reason="性能用例只在 XUANPU_TEST_PERF=on 时跑")]

A = scope_for("own_a")
DIMS = 512


async def p95(fn: Callable[[], Awaitable[Any]], runs: int = 20) -> float:
    """跑 ``runs`` 次，交回 p95 毫秒。"""
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        await fn()
        times.append((time.perf_counter() - t) * 1000)
    return float(np.percentile(times, 95))


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SqliteStorage]:
    """迁过 ``memory_vector`` 的 SQLite 库。"""
    st = await SqliteStorage.open(tmp_path / "p.db", blob_dir=tmp_path / "b",
                                  migration_sets=("core", "memory_vector"))
    try:
        yield st
    finally:
        await st.close()


async def _fill(storage: SqliteStorage, index: SqliteVectorIndex, n: int, ns: str) -> None:
    """一个事务里存 n 条随机向量。"""
    rng = np.random.default_rng(7)
    async with storage.unit_of_work(A):
        for i in range(n):
            vec = tuple(float(x) for x in rng.standard_normal(DIMS))
            await index.upsert(A, ns, f"a{i:05d}", vec, model="m", label=OWNER_LABEL)


async def test_vector_search_targets(storage: SqliteStorage) -> None:
    """2 万条热 ≤ 25 ms；冷读 2 万 ≤ 800 ms、2 千 ≤ 100 ms。"""
    index = SqliteVectorIndex.of(storage, max_rows=20_000)
    await _fill(storage, index, 20_000, NS_ASSERTION)
    await _fill(storage, index, 2_000, "small")
    q = tuple(1.0 for _ in range(DIMS))

    async def cold(ns: str) -> None:
        """新缓存一次。"""
        await SqliteVectorIndex(storage._db, cache=MatrixCache()).search(  # noqa: SLF001
            A, ns, q, model="m", limit=20)

    assert await p95(lambda: cold(NS_ASSERTION), runs=5) <= 800
    assert await p95(lambda: cold("small"), runs=10) <= 100
    await index.search(A, NS_ASSERTION, q, model="m")
    assert await p95(lambda: index.search(A, NS_ASSERTION, q, model="m")) <= 25


async def test_related_50k_edges(storage: SqliteStorage) -> None:
    """5 万条边上 ``related(hops=2, limit=20)`` ≤ 80 ms。"""
    mem = MemoryService(storage=lambda: storage, clock=lambda: __import__(
        "datetime").datetime.now(__import__("datetime").UTC), relation_map=True)
    rec = await mem.record(A, AssertionDraft(
        subject=SubjectRef("person", "起点"), predicate="note.备注", value="x",
        provenance="owner_said", source_kind="conversation", source_ref=None, label=OWNER_LABEL))
    start = str(rec.subject)
    maps = MapDocs()
    async with storage.unit_of_work(A) as uow:
        for i in range(50_000):
            # 起点连 10 个，别的节点之间成网
            s = start if i < 10 else f"ent_n{i % 5000:05d}"
            o = f"ent_n{(i * 7) % 5000:05d}"
            await maps.put_edge(uow, A, Edge(f"rln_{i:06d}", s, "rel.x", o, "entity", (rec.id,),
                                             "owner", "owner_said", "active", OWNER_LABEL))
    assert await p95(lambda: mem.related(A, entity_id=start, hops=2, limit=20)) <= 80


async def test_ledger_overhead_and_context(storage: SqliteStorage) -> None:
    """账本一次写多出的投影开销 ≤ 10 ms；``semantic()`` ≤ 1 s；管家 ``context()`` ≤ 1.5 s。"""
    import datetime as dt

    def now() -> dt.datetime:
        """墙上时钟。"""
        return dt.datetime.now(dt.UTC)

    index = SqliteVectorIndex.of(storage)
    deps = VectorDeps(index=lambda: index, embedder=lambda: FakeEmbedder(dims=64),
                      budget=FakeBudget)
    plain = MemoryService(storage=lambda: storage, clock=now)
    mapped = MemoryService(storage=lambda: storage, clock=now, relation_map=True, vectors=deps)

    async def write(mem: MemoryService, i: int) -> None:
        """记一条随手记。"""
        await mem.record(A, AssertionDraft(
            subject=SubjectRef("person", f"人{i % 300:03d}"), predicate="note.备注",
            value=f"第{i}件事，和人{(i + 1) % 300:03d}有关", provenance="owner_said",
            source_kind="conversation", source_ref=None, label=OWNER_LABEL))

    counter = iter(range(10_000))
    base = await p95(lambda: write(plain, next(counter)), runs=40)
    over = await p95(lambda: write(mapped, next(counter)), runs=40)
    assert over - base <= 10, (base, over)
    assert await p95(lambda: mapped.semantic(A, "人001 的事"), runs=10) <= 1000
    ext = RelationMapExtension(memory=lambda: mapped)
    assert await p95(lambda: ext.context(A, "明天见人001 聊人002 的事"), runs=10) <= 1500
