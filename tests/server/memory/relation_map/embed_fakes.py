"""``OwnerEmbedder`` 测试用的假向量服务（``httpx.MockTransport``）与组装。"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from server.kernel.models.embedding import OwnerEmbedder
from server.kernel.models.keys import ProviderSettings
from server.kernel.models.providers import load_presets, provider_config
from server.kernel.models.usage import UsageLedger
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.gate import TableGate
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.secrets import MemorySecretVault
from tests.server.models_usage.fake_provider import FakeEgress

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.models.ports import UsageBudget, UsagePurpose, Vector
    from server.kernel.scope import Scope

PRESETS = load_presets()
KEY = "sk-test-embed-0000"
T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def fake_vector(text: str, dims: int) -> list[float]:
    """按文字的 sha256 确定地造一个（未归一化的）向量。"""
    seed = hashlib.sha256(text.encode()).digest()
    return [((seed[i % 32] + i) % 17) - 8.0 + 0.5 for i in range(dims)]


class FakeEmbeddingService:
    """假 ``/embeddings``：记下请求；``status`` 不是 200 时照这个状态码回。"""

    def __init__(self, dims: int = 512) -> None:
        """维数与请求记录。"""
        self.dims = dims
        self.status = 200
        self.garbage = False
        """为真时交回 200 但形状不对的结果。"""
        self.requests: list[dict[str, Any]] = []
        self.auth: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        """回应一次请求。"""
        body = json.loads(request.content)
        self.requests.append(body)
        self.auth.append(request.headers.get("authorization", ""))
        if self.garbage:
            return httpx.Response(200, json={"data": [{"index": "x"}]})
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "nope"}})
        data = [{"index": i, "embedding": fake_vector(t, self.dims)}
                for i, t in enumerate(body["input"])]
        return httpx.Response(200, json={"data": list(reversed(data)),
                                         "usage": {"prompt_tokens": 7 * len(data)}})


class Embed:
    """一套接好的 ``OwnerEmbedder``；``kind`` 是主人配的服务商（为 None 不配）。"""

    def __init__(self, budget: UsageBudget, *, kind: str | None = "openai") -> None:
        """全新的内存存储与保管库、假出口、表判闸门、假向量服务。"""
        self.storage = MemoryStorage(clock=lambda: T0)
        self.settings = ProviderSettings(self.storage, MemorySecretVault(), PRESETS,
                                         clock=lambda: T0)
        self.ledger = UsageLedger(self.storage, FakeOwnerProfiles(), clock=lambda: T0)
        self.gate = TableGate(budget)
        self.service = FakeEmbeddingService()
        self.embedder = OwnerEmbedder(
            settings=self.settings, ledger=self.ledger, budget=budget, gate=self.gate,
            egress=FakeEgress(hosts={"api.openai.com": ["104.18.6.192"],
                                     "llm.example": ["104.18.7.1"]}),
            allow_private_base_url=False,
            client=lambda: httpx.AsyncClient(transport=httpx.MockTransport(self.service.handler)))
        self._kind = kind
        self._seeded = False

    async def seed(self, scope: Scope) -> None:
        """第一次用时存配置。"""
        if self._seeded or self._kind is None:
            return
        self._seeded = True
        if self._kind == "openai":
            config = provider_config("openai", base_url=None, models=None, presets=PRESETS)
        else:
            config = provider_config("openai_compatible", base_url="https://llm.example/v1",
                                     models={"balanced": "qwen"}, presets=PRESETS)
        await self.settings.save(scope, config, KEY)


class LazyEmbedder:
    """契约钩子要同步造：第一次用时才存配置，再转给真实现。"""

    def __init__(self, env: Embed) -> None:
        """引用环境。"""
        self.env = env

    async def available(self, scope: Scope) -> bool:
        """转发。"""
        await self.env.seed(scope)
        return await self.env.embedder.available(scope)

    async def model(self, scope: Scope) -> str | None:
        """转发。"""
        await self.env.seed(scope)
        return await self.env.embedder.model(scope)

    async def embed(self, scope: Scope, texts: Sequence[str], *,
                    purpose: UsagePurpose) -> list[Vector]:
        """转发。"""
        await self.env.seed(scope)
        return await self.env.embedder.embed(scope, texts, purpose=purpose)
