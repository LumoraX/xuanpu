"""模型网关与用量的假实现（规范第 7.2 节）：按脚本回放的模型、可设状态的预算、只记账的计量。"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from server.kernel.models.ports import (
    EMBED_MAX_CHARS,
    EMBED_MAX_TEXTS,
    STOPPED_NEAR_CAP,
    BudgetExceeded,
    BudgetVerdict,
    EmbeddingUnavailable,
    ModelNotConfigured,
    ModelResponse,
    ProviderInfo,
    Usage,
    UsagePurpose,
    WebSearchUnsupported,
    refuse_secret_inputs,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.models.ports import BudgetState, ModelRequest, UsageBudget, Vector
    from server.kernel.scope import Scope

_REASONS: dict[str, str] = {
    "near_cap": "本月用量快到上限，主动的工作和查证先停下，你交代的事照常办",
    "over_cap": "本月用量已超上限，主动的工作和查证先停下，你交代的事照常办",
}


class FakeBudget:
    """可设状态的用量预算：``near_cap`` 起只拦主动工作与查证。"""

    def __init__(self, state: BudgetState = "normal") -> None:
        """初始状态；测试可直接改 ``current``。"""
        self.current: BudgetState = state
        self.asked: list[tuple[str, UsagePurpose]] = []

    async def admit(self, scope: Scope, purpose: UsagePurpose) -> BudgetVerdict:
        """按用途与当前状态给结论，并记下谁问过。"""
        self.asked.append((scope.owner_id, purpose))
        if self.current != "normal" and purpose in STOPPED_NEAR_CAP:
            return BudgetVerdict(False, self.current, _REASONS[self.current])
        return BudgetVerdict(True, self.current, "用量正常" if self.current == "normal"
                             else "这类用途不受用量上限影响")

    async def state(self, scope: Scope) -> BudgetState:
        """当前状态。"""
        return self.current


CONFIGURED = ProviderInfo(
    configured=True, provider="scripted", display_name="脚本模型",
    models={"fast": "scripted-fast", "balanced": "scripted-balanced", "deep": "scripted-deep"},
    supports_web_search=True, key_hint="sk-…test", base_url_host=None)
"""缺省的服务商信息：配好了、支持联网搜索。"""

UNCONFIGURED = ProviderInfo(configured=False, provider=None, display_name=None, models={},
                            supports_web_search=False, key_hint=None, base_url_host=None)
"""没配密钥时的服务商信息。"""


def reply(text: str, *, citations: tuple[str, ...] = (), input_tokens: int = 10,
          output_tokens: int = 5) -> ModelResponse:
    """造一条脚本回答。"""
    return ModelResponse(text=text, tool_calls=[], citations=list(citations),
                         usage=Usage(input_tokens, output_tokens, Decimal("0.001")))


@dataclass(frozen=True)
class ModelCall:
    """``ScriptedModel`` 记下的一次调用。"""

    owner_id: str
    request: ModelRequest
    purpose: UsagePurpose
    commission_id: str | None


if TYPE_CHECKING:
    Step = ModelResponse | Exception | Callable[[ModelRequest], ModelResponse]
    """脚本的一步：回答、要抛的异常，或按请求算回答的函数。"""


class ScriptedModel:
    """按脚本回放的模型网关：每次 ``complete`` 取脚本里的下一步。

    一步可以是回答、要抛的异常，或按请求算回答的函数。``input_labels`` 里有 secret 的最先拒绝
    （``SecretInputRefused``，不问预算、不记调用）。给了 ``budget`` 就先问它，不放行抛
    ``BudgetExceeded``；没配服务商抛 ``ModelNotConfigured``；要联网搜索而服务商不支持抛
    ``WebSearchUnsupported``。脚本用完再调抛 ``AssertionError``（测试写少了）。
    """

    def __init__(self, script: list[Step] | None = None, *,
                 provider_info: ProviderInfo = CONFIGURED,
                 budget: UsageBudget | None = None) -> None:
        """脚本、服务商信息与可选的预算。"""
        self.script: list[Step] = list(script or [])
        self.info = provider_info
        self.budget = budget
        self.calls: list[ModelCall] = []

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """按脚本回答一次。"""
        refuse_secret_inputs(request)
        if not self.info.configured:
            raise ModelNotConfigured("还没配模型密钥")
        if request.web_search and not self.info.supports_web_search:
            raise WebSearchUnsupported("这个模型不支持联网搜索")
        if self.budget is not None:
            verdict = await self.budget.admit(scope, purpose)
            if not verdict.allowed:
                raise BudgetExceeded(verdict.state, verdict.reason)
        self.calls.append(ModelCall(scope.owner_id, request, purpose, commission_id))
        if not self.script:
            raise AssertionError("ScriptedModel 的脚本用完了")
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, ModelResponse):
            return step
        return step(request)

    async def provider(self, scope: Scope) -> ProviderInfo:
        """服务商信息；没配也不抛错。"""
        return self.info


@dataclass(frozen=True)
class SearchUsage:
    """``FakeMeter`` 记下的一笔搜索用量。"""

    owner_id: str
    purpose: UsagePurpose
    provider: str
    calls: int
    cost_estimate: Decimal | None
    commission_id: str | None


class FakeMeter:
    """只记账的计量。"""

    def __init__(self) -> None:
        """空账本。"""
        self.searches: list[SearchUsage] = []

    async def record_search(self, scope: Scope, *, purpose: UsagePurpose, provider: str,
                            calls: int = 1, cost_estimate: Decimal | None,
                            commission_id: str | None = None) -> None:
        """记一笔；次数要是正数。"""
        if calls < 1:
            raise ValueError("搜索次数要是正数")
        self.searches.append(SearchUsage(scope.owner_id, purpose, provider, calls,
                                         cost_estimate, commission_id))


FAKE_EMBED_MODEL = "fake-embed-64"
"""``FakeEmbedder.model`` 交回的模型名。"""


def _unit_vector(text: str, dims: int) -> Vector:
    """按文字的 SHA-256 确定性地展开成 ``dims`` 个分量，再归一成单位向量。"""
    values: list[float] = []
    counter = 0
    while len(values) < dims:
        digest = hashlib.sha256(f"{counter}:{text}".encode()).digest()
        values.extend(b / 127.5 - 1.0 for b in digest)
        counter += 1
    raw = values[:dims]
    norm = math.sqrt(sum(x * x for x in raw))
    return tuple(x / norm for x in raw)


class FakeEmbedder:
    """假向量化器（契约稿第 8.2 节）：同一文字同一单位向量，不出网。

    给了 ``budget`` 时先 ``admit``，不放行抛 ``BudgetExceeded``；超过 64 段或单段超过 2000 字抛
    ``ValueError``；``available=False`` 时 ``embed`` 抛 ``EmbeddingUnavailable``。
    """

    def __init__(self, dims: int = 64, available: bool = True, *,
                 budget: UsageBudget | None = None) -> None:
        """维数、可不可用与可选的预算；``calls`` 记下每次向量化的（主人，用途，段数）。"""
        if dims < 1:
            raise ValueError("dims 要是正数")
        self.dims = dims
        self.is_available = available
        self.budget = budget
        self.calls: list[tuple[str, UsagePurpose, int]] = []

    async def available(self, scope: Scope) -> bool:
        """可不可用。"""
        return self.is_available

    async def model(self, scope: Scope) -> str | None:
        """固定的模型名；不可用为 ``None``。"""
        return FAKE_EMBED_MODEL if self.is_available else None

    async def embed(self, scope: Scope, texts: Sequence[str], *,
                    purpose: UsagePurpose) -> list[Vector]:
        """先查不可用与批量上限，再问预算，最后逐段算向量。"""
        if not self.is_available:
            raise EmbeddingUnavailable("没有可用的向量模型")
        if len(texts) > EMBED_MAX_TEXTS:
            raise ValueError(f"一次至多 {EMBED_MAX_TEXTS} 段，收到 {len(texts)} 段")
        if any(len(text) > EMBED_MAX_CHARS for text in texts):
            raise ValueError(f"每段至多 {EMBED_MAX_CHARS} 字")
        if self.budget is not None:
            verdict = await self.budget.admit(scope, purpose)
            if not verdict.allowed:
                raise BudgetExceeded(verdict.state, verdict.reason)
        self.calls.append((scope.owner_id, purpose, len(texts)))
        return [_unit_vector(text, self.dims) for text in texts]
