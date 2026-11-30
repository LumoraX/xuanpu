"""模型网关与用量的假实现（规范第 7.2 节）：按脚本回放的模型、可设状态的预算、只记账的计量。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from server.kernel.models.ports import (
    STOPPED_NEAR_CAP,
    BudgetExceeded,
    BudgetVerdict,
    ModelNotConfigured,
    ModelResponse,
    ProviderInfo,
    Usage,
    UsagePurpose,
    WebSearchUnsupported,
    refuse_secret_inputs,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.models.ports import BudgetState, ModelRequest, UsageBudget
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
