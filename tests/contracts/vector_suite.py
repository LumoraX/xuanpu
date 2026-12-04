"""向量化与向量索引的契约套件（契约稿第 8.2、8.3 节）。

``EmbedderContract``：假实现在 W3-0 跑，N5 的真实现继承再跑；钩子 ``make_embedder(budget, *, available)``。
``VectorIndexContract``：内存版在 W3-0 跑，N5 的 SQLite、Postgres 两份继承再跑；钩子 ``make_index(max_rows)``。

Review Focus 第 4 条：已有 2 万条时再 ``upsert`` 一条已存在的 id 是更新、不算超额；第 20001 个新 id
才抛 ``QuotaExceededError``。

本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.errors import QuotaExceededError
from server.kernel.models.ports import (
    EMBED_MAX_CHARS,
    EMBED_MAX_TEXTS,
    BudgetExceeded,
    EmbeddingUnavailable,
    UsagePurpose,
)
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.models.ports import Embedder, UsageBudget
    from server.kernel.storage.vector import InMemoryVectorIndex

A = scope_for("own_a")
B = scope_for("own_b")
NS = "assertion"
M1 = "m1"
QUOTA = 20_000


class EmbedderContract:
    """``Embedder`` 的契约：确定、单位长度、不可用时抛错、用途受预算管、批量上限。"""

    def make_embedder(self, budget: UsageBudget, *, available: bool) -> Embedder:
        """钩子：用这份预算造一个向量化器；``available=False`` 时它不可用。"""
        raise NotImplementedError

    async def test_same_text_same_vector(self) -> None:
        """同一文字同一向量，不同文字不同向量，每个向量都是单位长度。"""
        e = self.make_embedder(FakeBudget(), available=True)
        v = await e.embed(A, ["老张", "老张", "王总"], purpose=UsagePurpose.INDEXING)
        assert len(v) == 3
        assert v[0] == v[1] != v[2]
        assert all(abs(sum(x * x for x in vec) - 1) < 1e-9 for vec in v)
        assert await e.model(A)

    async def test_unavailable_raises(self) -> None:
        """不可用：``available`` 假、``model`` 为 ``None``、``embed`` 抛 ``EmbeddingUnavailable``。"""
        e = self.make_embedder(FakeBudget(), available=False)
        assert await e.available(A) is False
        assert await e.model(A) is None
        with pytest.raises(EmbeddingUnavailable) as raised:
            await e.embed(A, ["老张"], purpose=UsagePurpose.INDEXING)
        assert (raised.value.code, raised.value.status) == ("embedding_unavailable", 409)

    async def test_purpose_indexing_stops_near_cap(self) -> None:
        """快到上限：``INDEXING`` 抛 ``BudgetExceeded``，``OWNER_TASK`` 照常。"""
        e = self.make_embedder(FakeBudget("near_cap"), available=True)
        with pytest.raises(BudgetExceeded):
            await e.embed(A, ["老张"], purpose=UsagePurpose.INDEXING)
        assert len(await e.embed(A, ["老张"], purpose=UsagePurpose.OWNER_TASK)) == 1

    async def test_batch_limit_64(self) -> None:
        """64 段过；65 段 ``ValueError``；一段 2001 字 ``ValueError``。"""
        e = self.make_embedder(FakeBudget(), available=True)
        texts = [f"第{i}段" for i in range(EMBED_MAX_TEXTS)]
        assert len(await e.embed(A, texts, purpose=UsagePurpose.INDEXING)) == EMBED_MAX_TEXTS
        with pytest.raises(ValueError, match="64"):
            await e.embed(A, [*texts, "多一段"], purpose=UsagePurpose.INDEXING)
        assert len(await e.embed(A, ["字" * EMBED_MAX_CHARS], purpose=UsagePurpose.INDEXING)) == 1
        with pytest.raises(ValueError, match="2000"):
            await e.embed(A, ["字" * (EMBED_MAX_CHARS + 1)], purpose=UsagePurpose.INDEXING)


class VectorIndexContract:
    """``VectorIndex`` 的契约：主人隔离、拒收外来、按模型、维数、余弦排序、上限、删除与注销、额度。"""

    def make_index(self, max_rows: int) -> InMemoryVectorIndex:
        """钩子：造一份每位主人每个命名空间至多 ``max_rows`` 条的向量索引。

        交回的对象除 ``VectorIndex`` 的四个方法外，还要有 ``index_entries``、``erase``（契约稿第 8.3 节）。
        """
        raise NotImplementedError

    async def test_isolation_between_owners(self) -> None:
        """主人 B 搜不到、数不到主人 A 的向量。"""
        index = self.make_index(QUOTA)
        await index.upsert(A, NS, "a1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        assert [h.id for h in await index.search(A, NS, (1.0, 0.0), model=M1)] == ["a1"]
        assert await index.search(B, NS, (1.0, 0.0), model=M1) == []
        assert await index.count(B, NS) == 0

    async def test_rejects_external_label(self) -> None:
        """外来标签的向量拒收：语义索引只建在主人自己的断言与文件上。"""
        index = self.make_index(QUOTA)
        with pytest.raises(ValueError, match="external"):
            await index.upsert(A, NS, "x1", (1.0, 0.0), model=M1, label=EXTERNAL_LABEL)
        assert await index.count(A, NS) == 0

    async def test_model_filter(self) -> None:
        """只在同一模型的向量里搜：存 m1、搜 m2 → 空。"""
        index = self.make_index(QUOTA)
        await index.upsert(A, NS, "a1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        assert await index.search(A, NS, (1.0, 0.0), model="m2") == []

    async def test_dimension_mismatch(self) -> None:
        """先存 2 维再存 3 维 → ``ValueError``；3 维查询 → ``ValueError``。"""
        index = self.make_index(QUOTA)
        await index.upsert(A, NS, "a1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        with pytest.raises(ValueError, match="维"):
            await index.upsert(A, NS, "a2", (1.0, 0.0, 0.0), model=M1, label=OWNER_LABEL)
        with pytest.raises(ValueError, match="维"):
            await index.search(A, NS, (1.0, 0.0, 0.0), model=M1)

    async def test_cosine_order(self) -> None:
        """按余弦相似度从大到小。"""
        index = self.make_index(QUOTA)
        await index.upsert(A, NS, "c", (0.0, 1.0), model=M1, label=OWNER_LABEL)
        await index.upsert(A, NS, "a", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        await index.upsert(A, NS, "b", (0.6, 0.8), model=M1, label=OWNER_LABEL)
        hits = await index.search(A, NS, (1.0, 0.0), model=M1)
        assert [h.id for h in hits] == ["a", "b", "c"]
        assert all(abs(h.score - s) < 1e-6 for h, s in zip(hits, (1.0, 0.6, 0.0), strict=True))

    async def test_limit(self) -> None:
        """``limit=2`` 只交回两条。"""
        index = self.make_index(QUOTA)
        for i, vec in enumerate(((1.0, 0.0), (0.6, 0.8), (0.0, 1.0))):
            await index.upsert(A, NS, f"v{i}", vec, model=M1, label=OWNER_LABEL)
        assert len(await index.search(A, NS, (1.0, 0.0), model=M1, limit=2)) == 2

    async def test_delete_and_inventory_erase(self) -> None:
        """``delete`` 后数为 0；``index_entries`` 按（命名空间，id）升序；``erase(A)`` 不动 B。"""
        index = self.make_index(QUOTA)
        await index.upsert(A, NS, "a1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        await index.delete(A, NS, "a1")
        assert await index.count(A, NS) == 0
        await index.upsert(A, NS, "a2", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        await index.upsert(A, "file", "f1", (0.0, 1.0), model=M1, label=OWNER_LABEL)
        await index.upsert(A, NS, "a1", (0.6, 0.8), model=M1, label=OWNER_LABEL)
        await index.upsert(B, NS, "b1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        assert await index.index_entries(A) == [(NS, "a1"), (NS, "a2"), ("file", "f1")]
        await index.erase(A)
        assert await index.index_entries(A) == []
        assert await index.count(A, NS) == 0
        assert await index.index_entries(B) == [(NS, "b1")]

    async def test_quota_20000(self) -> None:
        """存满 2 万个新 id 不抛；同一 id 再 upsert 不抛；第 20001 个新 id 抛 ``QuotaExceededError``。"""
        index = self.make_index(QUOTA)
        for i in range(QUOTA):
            await index.upsert(A, NS, f"id{i}", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        await index.upsert(A, NS, "id0", (0.0, 1.0), model=M1, label=OWNER_LABEL)
        assert await index.count(A, NS) == QUOTA
        with pytest.raises(QuotaExceededError):
            await index.upsert(A, NS, "new", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        assert await index.count(A, NS) == QUOTA
        await index.upsert(A, "file", "f1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
        await index.upsert(B, NS, "b1", (1.0, 0.0), model=M1, label=OWNER_LABEL)
