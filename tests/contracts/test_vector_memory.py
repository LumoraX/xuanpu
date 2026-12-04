"""用假实现与内存版跑向量化、向量索引的契约套件（契约稿第 8.2、8.3 节），外加用途与预算的一条。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.models.ports import STOPPED_NEAR_CAP, UsagePurpose
from server.kernel.storage.vector import InMemoryVectorIndex
from tests.contracts.vector_suite import EmbedderContract, VectorIndexContract
from tests.fakes.models import FakeEmbedder
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.models.ports import Embedder, UsageBudget


class TestFakeEmbedder(EmbedderContract):
    """``FakeEmbedder`` 过向量化契约。"""

    def make_embedder(self, budget: UsageBudget, *, available: bool) -> Embedder:
        """带预算的假向量化器。"""
        return FakeEmbedder(available=available, budget=budget)


class TestInMemoryVectorIndex(VectorIndexContract):
    """``InMemoryVectorIndex`` 过向量索引契约。"""

    def make_index(self, max_rows: int) -> InMemoryVectorIndex:
        """内存版向量索引。"""
        return InMemoryVectorIndex(max_rows=max_rows)


def test_indexing_stops_near_cap_in_policy() -> None:
    """``INDEXING`` 快到上限先停；主人交代的事不停。"""
    assert UsagePurpose.INDEXING in STOPPED_NEAR_CAP
    assert UsagePurpose.OWNER_TASK not in STOPPED_NEAR_CAP
    assert UsagePurpose.INDEXING.value == "indexing"


async def test_fake_embedder_model_name_and_dims() -> None:
    """假实现的模型名固定、维数可设。"""
    e = FakeEmbedder(dims=8)
    scope = scope_for("own_a")
    assert await e.model(scope) == "fake-embed-64"
    (vec,) = await e.embed(scope, ["老张"], purpose=UsagePurpose.INDEXING)
    assert len(vec) == 8
