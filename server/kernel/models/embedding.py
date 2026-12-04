"""``Embedder`` 的真实现 ``OwnerEmbedder``：用主人自己的密钥把文字向量化（契约稿第 8.2 节，N5 设计稿 5.11）。

红线 5 的现状：taifeng 稳定层没有向量接口，这里用 ``httpx`` 直接调服务商的 ``/embeddings``（不
monkeypatch、不 fork），已登记进产品差距并回 taifeng 立项；有了接口就换实现，``Embedder`` 端口不变。

一次调用：

1. 主人没配模型、或配的不是 ``openai``（兼容接口不知道向量模型叫什么）→ ``EmbeddingUnavailable``；
2. 段数、字数超了 → ``ValueError``（调用方的错）；
3. 问用量预算，不放行 → ``BudgetExceeded``（``INDEXING`` 快到上限先停）；
4. 过闸 ``MODEL_CALL``，不是 ``allow`` → ``ModelCallDenied``；
5. 出口检查 ``base_url``，取密钥，``POST {base_url}/embeddings``；
6. 记一笔用量（用途原样，按条数与 token 估价）并给闸门留痕；正文不进日志、留痕与用量。

调用方只把非 secret 断言的文字传进来（``refuse_secret_inputs`` 的同一条规则由调用方保证；契约测试用
secret 断言验证调用方不传）。
"""

from __future__ import annotations

import hashlib
import logging
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import numpy as np

from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.models.call_parts import ModelCallDenied, ProviderCallFailed
from server.kernel.models.ports import (
    EMBED_MAX_CHARS,
    EMBED_MAX_TEXTS,
    BudgetExceeded,
    EmbeddingUnavailable,
    ModelKeyRejected,
    UsagePurpose,
)
from server.kernel.models.providers import check_base_url
from server.kernel.models.usage import CallRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.gate.ports import Gate
    from server.kernel.models.keys import ProviderSettings, StoredProvider
    from server.kernel.models.ports import UsageBudget, Vector
    from server.kernel.models.providers import ProviderEgress
    from server.kernel.models.usage import Outcome, UsageLedger
    from server.kernel.scope import Scope

logger = logging.getLogger(__name__)

__all__ = ["EMBED_MODEL", "EMBED_PRICE_PER_MILLION", "OwnerEmbedder"]

EMBED_MODEL = "text-embedding-3-small"
"""``openai`` 用的向量模型。"""
EMBED_PRICE_PER_MILLION = Decimal("0.02")
"""``text-embedding-3-small`` 每百万 token 的估价（美元，2026-12 公开价）。"""
EMBED_TIER = "embedding"
"""用量账本里这类调用的档位名。"""


def _tag(owner_id: str) -> str:
    """日志里的主人：只放 id 的哈希前 12 位。"""
    return hashlib.sha256(owner_id.encode()).hexdigest()[:12]


def _failure(status: int) -> str:
    """HTTP 状态码对到 taifeng 的失败类别。"""
    if status == 429:
        return "provider_rate_limit"
    if status >= 500:
        return "provider_internal"
    return "invalid_request"


def _unit(values: Sequence[float]) -> Vector:
    """归一化成单位向量（服务商给的已是单位长度，这里再保证一次）。"""
    arr = np.asarray(values, dtype=np.float64)
    norm = float(np.linalg.norm(arr))
    if norm == 0.0:
        raise ProviderCallFailed("向量服务交回了零向量", failure_class="invalid_response",
                                 accepted=True)
    return tuple(float(x) for x in arr / norm)


class OwnerEmbedder:
    """``Embedder`` 的真实现：每位主人用自己的密钥，每次过预算与闸门并记用量。"""

    def __init__(self, *, settings: ProviderSettings, ledger: UsageLedger, budget: UsageBudget,
                 gate: Gate, egress: ProviderEgress, allow_private_base_url: bool,
                 dims: int = 512, timeout_seconds: float = 10.0,
                 client: Callable[[], httpx.AsyncClient] | None = None) -> None:
        """
        Args:
            settings: 主人的供应商配置与密钥。
            ledger: 用量账本。
            budget: 用量预算。
            gate: 闸门。
            egress: 解析主机（出口检查用）。
            allow_private_base_url: 自托管时为真，允许回环与私有地址。
            dims: 向量维数（写进模型名，维数变了就是换了模型）。
            timeout_seconds: 一次请求的时限。
            client: 造 HTTP 客户端的办法（测试注入假传输）；缺省 ``httpx.AsyncClient``。
        """
        self._settings = settings
        self._ledger = ledger
        self._budget = budget
        self._gate = gate
        self._egress = egress
        self._allow_private = allow_private_base_url
        self._dims = dims
        self._timeout = timeout_seconds
        self._client = client or (lambda: httpx.AsyncClient(timeout=timeout_seconds))

    async def _stored(self, scope: Scope) -> StoredProvider | None:
        """可用的配置：配了 ``openai`` 且密钥没被拒过；否则 None。"""
        stored = await self._settings.current(scope)
        if stored is None or stored.kind != "openai" or stored.key_state == "rejected":
            return None
        return stored

    async def available(self, scope: Scope) -> bool:
        """主人配了 ``openai`` 且密钥可用。"""
        return await self._stored(scope) is not None

    async def model(self, scope: Scope) -> str | None:
        """向量出自哪个模型（含维数）；不可用为 None。"""
        if await self._stored(scope) is None:
            return None
        return f"openai/{EMBED_MODEL}@{self._dims}"

    async def embed(self, scope: Scope, texts: Sequence[str], *,
                    purpose: UsagePurpose) -> list[Vector]:
        """见模块说明。"""
        stored = await self._stored(scope)
        if stored is None:
            raise EmbeddingUnavailable("当前模型服务商不提供语义检索（只有 OpenAI 提供）")
        if len(texts) > EMBED_MAX_TEXTS:
            raise ValueError(f"一次至多 {EMBED_MAX_TEXTS} 段，收到 {len(texts)} 段")
        if any(len(t) > EMBED_MAX_CHARS for t in texts):
            raise ValueError(f"每段至多 {EMBED_MAX_CHARS} 字")
        if not texts:
            return []
        verdict = await self._budget.admit(scope, purpose)
        if not verdict.allowed:
            raise BudgetExceeded(verdict.state, verdict.reason)
        origin = Origin.OWNER_SAID if scope.actor.kind == "owner" else Origin.BUTLER_DRAFTED
        decision = await self._gate.decide(GateRequest(
            scope=scope, effect=EffectClass.MODEL_CALL, action="models.embed", target="self",
            input_labels=(), origin=origin, summary=f"向量化 {len(texts)} 段文字",
            change="none", purpose=purpose))
        if decision.verdict != "allow":
            raise ModelCallDenied(decision.reason)
        outcome: Outcome = "failed"
        tokens: int | None = None
        sent = False
        try:
            await check_base_url(stored.base_url, allow_private=self._allow_private,
                                 resolve=self._egress.resolve)
            key = await self._settings.api_key(scope, stored)
            sent = True
            vectors, tokens = await self._post(scope, stored.base_url, key, list(texts))
            outcome = "ok"
            return vectors
        except anyio.get_cancelled_exc_class():
            outcome = "cancelled"
            raise
        finally:
            with anyio.CancelScope(shield=True):
                await self._settle(scope, decision.decision_id, purpose, texts, tokens,
                                   outcome, sent=sent)

    async def _post(self, scope: Scope, base_url: str, key: str,
                    texts: list[str]) -> tuple[list[Vector], int | None]:
        """发请求并解析；按状态码换成网关的错误（信息里不带密钥与地址）。"""
        body = {"model": EMBED_MODEL, "input": texts, "dimensions": self._dims}
        try:
            async with self._client() as client:
                resp = await client.post(base_url.rstrip("/") + "/embeddings", json=body,
                                         headers={"Authorization": f"Bearer {key}"},
                                         timeout=self._timeout)
        except httpx.HTTPError as exc:
            raise ProviderCallFailed("向量服务暂时连不上，请稍后再试",
                                     failure_class="provider_transport", accepted=False) from exc
        if resp.status_code == 401:
            # 不在这里把主人的密钥标成失效：那是网关看到对话调用被拒时的事，向量这条旁路不越俎代庖
            raise ModelKeyRejected("模型服务商拒绝了这把密钥（向量化）")
        if resp.status_code in (403, 404):
            raise EmbeddingUnavailable("这把密钥用不了向量模型")
        if resp.status_code != 200:
            failure = _failure(resp.status_code)
            logger.warning("向量化失败：owner=%s status=%d", _tag(scope.owner_id),
                           resp.status_code)
            raise ProviderCallFailed(f"向量服务暂时不可用（{failure}），请稍后再试",
                                     failure_class=failure, accepted=resp.status_code < 500)
        try:
            return self._parse(resp.json(), len(texts))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            # 服务商交回的不是约定的形状：按服务商出错处理，调用方会退回文字检索
            raise ProviderCallFailed("向量服务交回的结果对不上", failure_class="invalid_response",
                                     accepted=True) from exc

    def _parse(self, data: Any, n: int) -> tuple[list[Vector], int | None]:
        """按 ``index`` 排好每段的向量；条数、维数不对按服务商出错处理。"""
        items = sorted(data.get("data", []), key=lambda d: int(d["index"]))
        if len(items) != n or any(len(d["embedding"]) != self._dims for d in items):
            raise ProviderCallFailed("向量服务交回的结果对不上", failure_class="invalid_response",
                                     accepted=True)
        usage = data.get("usage") or {}
        tokens = usage.get("prompt_tokens")
        return [_unit(d["embedding"]) for d in items], None if tokens is None else int(tokens)

    async def _settle(self, scope: Scope, decision_id: str, purpose: UsagePurpose,
                      texts: Sequence[str], tokens: int | None, outcome: Outcome, *,
                      sent: bool) -> None:
        """出过网就记一笔用量（没回 token 按字数估）；无论如何给闸门留痕。"""
        try:
            if sent:
                used = tokens if tokens is not None else sum(len(t) for t in texts) // 2 + 1
                await self._ledger.record_call(scope, CallRecord(
                    purpose=purpose, tier=EMBED_TIER, provider="openai", model=EMBED_MODEL,
                    input_tokens=used, output_tokens=0, search_calls=0,
                    cost_estimate=EMBED_PRICE_PER_MILLION * used / Decimal(1_000_000),
                    outcome=outcome, estimated=tokens is None, commission_id=None))
        finally:
            await self._gate.record(scope, decision_id,
                                    outcome="done" if outcome == "ok" else "failed",
                                    receipt_ref=None)
