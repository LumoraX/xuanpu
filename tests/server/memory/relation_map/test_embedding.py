"""``OwnerEmbedder`` 过 ``EmbedderContract``（契约稿第 8.2 节），另验用量、留痕、出错与兼容接口不可用。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.kernel.models.call_parts import ProviderCallFailed
from server.kernel.models.ports import EmbeddingUnavailable, ModelKeyRejected, UsagePurpose
from tests.contracts.vector_suite import EmbedderContract
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.server.memory.relation_map.embed_fakes import KEY, Embed, LazyEmbedder

if TYPE_CHECKING:
    from server.kernel.models.ports import Embedder, UsageBudget

A = scope_for("own_a")


class TestOwnerEmbedder(EmbedderContract):
    """真实现过契约。"""

    def make_embedder(self, budget: UsageBudget, *, available: bool) -> Embedder:
        """不可用 = 主人没配模型。"""
        return LazyEmbedder(Embed(budget, kind="openai" if available else None))


async def test_request_usage_and_gate_record() -> None:
    """请求带模型、维数与密钥；一次记一笔 ``indexing`` 用量（不含正文）；闸门留痕。"""
    env = Embed(FakeBudget())
    await env.seed(A)
    assert await env.embedder.model(A) == "openai/text-embedding-3-small@512"
    vecs = await env.embedder.embed(A, ["老张在华辰", "王总"], purpose=UsagePurpose.INDEXING)
    assert len(vecs) == 2 and len(vecs[0]) == 512
    (req,) = env.service.requests
    assert (req["model"], req["dimensions"], req["input"]) == (
        "text-embedding-3-small", 512, ["老张在华辰", "王总"])
    assert env.service.auth == [f"Bearer {KEY}"]
    events = await env.storage.read(A, types=["usage.ModelCalled"])
    payloads = [e.payload for e in events]
    assert len(payloads) == 1 and payloads[0]["purpose"] == "indexing"
    assert payloads[0]["input_tokens"] == 14 and "老张" not in str(payloads)
    month = await env.ledger.month(A)
    assert "indexing" in str(month)
    assert [r.action for r in env.gate.requests][-1] == "models.embed"


async def test_compatible_provider_unavailable() -> None:
    """兼容接口：不可用、模型为 None、向量化抛 ``EmbeddingUnavailable``，不出网。"""
    env = Embed(FakeBudget(), kind="openai_compatible")
    await env.seed(A)
    assert not await env.embedder.available(A)
    with pytest.raises(EmbeddingUnavailable):
        await env.embedder.embed(A, ["x"], purpose=UsagePurpose.INDEXING)
    assert env.service.requests == []


@pytest.mark.parametrize(("status", "error"), [
    (401, ModelKeyRejected), (429, ProviderCallFailed), (503, ProviderCallFailed),
    (404, EmbeddingUnavailable)])
async def test_errors_mapped(status: int, error: type[Exception]) -> None:
    """401 密钥被拒（不标记主人的密钥失效）、429/5xx 暂时不可用、404 这把密钥用不了向量模型。"""
    env = Embed(FakeBudget())
    await env.seed(A)
    env.service.status = status
    with pytest.raises(error):
        await env.embedder.embed(A, ["x"], purpose=UsagePurpose.INDEXING)
    assert await env.embedder.available(A)


async def test_malformed_response_is_provider_error() -> None:
    """服务商交回形状不对的结果：按服务商出错（ProviderCallFailed），不漏出别的异常（全分支评审应修 6）。"""
    env = Embed(FakeBudget())
    await env.seed(A)
    env.service.garbage = True
    with pytest.raises(ProviderCallFailed):
        await env.embedder.embed(A, ["x"], purpose=UsagePurpose.INDEXING)
