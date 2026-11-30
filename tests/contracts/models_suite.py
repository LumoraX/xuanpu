"""模型网关与用量预算的契约（规范第 7.2 节）：假实现与 L10 的真实现都过同一套。

用法：

- ``UsageBudgetContract``：实现 ``make_budget(state)``，造一个本月用量处在 ``state`` 的预算；
- ``ModelGatewayContract``：实现 ``make_gateway(budget, *, configured, web_search)``，造一个经给定
  预算放行的网关；``configured=False`` 是主人还没配密钥，``web_search=False`` 是服务商不支持联网搜索。
  这里的用例都在真的调用服务商之前就有结论，不需要服务商回答。

本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.models.ports import (
    STOPPED_NEAR_CAP,
    BudgetExceeded,
    ModelNotConfigured,
    ModelRequest,
    SecretInputRefused,
    UsagePurpose,
    WebSearchUnsupported,
)
from server.kernel.scope import OWNER_LABEL, Compartment, Label
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.models.ports import BudgetState, ModelGateway, UsageBudget

A = scope_for("own_a")
ASK = ModelRequest(tier="fast", messages=[{"role": "user", "content": "你好"}])
SECRET = Label(Compartment.private(), "owner", "secret")


class UsageBudgetContract:
    """``UsageBudget`` 的契约用例。"""

    async def make_budget(self, state: BudgetState) -> UsageBudget:
        """造一个本月用量处在 ``state`` 的预算。"""
        raise NotImplementedError

    @pytest.mark.parametrize("state", ["normal", "near_cap", "over_cap"])
    async def test_admit_by_purpose(self, state: Any) -> None:
        """快到上限起只停主动工作与查证；主人交代的事、匠人、引导永远放行；理由不为空。"""
        budget = await self.make_budget(state)
        assert await budget.state(A) == state
        stopped = set() if state == "normal" else STOPPED_NEAR_CAP
        for purpose in UsagePurpose:
            verdict = await budget.admit(A, purpose)
            assert verdict.allowed is (purpose not in stopped), purpose
            assert verdict.state == state
            assert verdict.reason


class ModelGatewayContract:
    """``ModelGateway`` 的契约用例（不需要服务商回答的那部分）。"""

    def make_gateway(self, budget: UsageBudget, *, configured: bool = True,
                     web_search: bool = True) -> ModelGateway:
        """造一个经 ``budget`` 放行的网关。"""
        raise NotImplementedError

    async def test_unconfigured_provider_does_not_raise(self) -> None:
        """没配密钥：``provider()`` 照常返回 ``configured=False``；``complete`` 才抛错。"""
        gateway = self.make_gateway(FakeBudget(), configured=False)
        info = await gateway.provider(A)
        assert info.configured is False and info.key_hint is None
        with pytest.raises(ModelNotConfigured):
            await gateway.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)

    async def test_budget_refusal_raises_with_state(self) -> None:
        """预算不放行（快到上限时的主动工作）抛 ``BudgetExceeded``，带着状态。"""
        gateway = self.make_gateway(FakeBudget("near_cap"))
        with pytest.raises(BudgetExceeded) as caught:
            await gateway.complete(A, ASK, purpose=UsagePurpose.PROACTIVE)
        assert caught.value.state == "near_cap"

    async def test_web_search_unsupported(self) -> None:
        """要联网搜索而服务商不支持抛 ``WebSearchUnsupported``。"""
        gateway = self.make_gateway(FakeBudget(), web_search=False)
        assert (await gateway.provider(A)).supports_web_search is False
        with pytest.raises(WebSearchUnsupported):
            await gateway.complete(A, ModelRequest(tier="fast", messages=[], web_search=True),
                                   purpose=UsagePurpose.OWNER_TASK)

    @pytest.mark.parametrize("purpose", list(UsagePurpose))
    async def test_secret_inputs_refused_before_anything(self, purpose: UsagePurpose) -> None:
        """``input_labels`` 里有 secret：抛 ``SecretInputRefused``，连预算都不问，什么都不发。"""
        budget = FakeBudget()
        gateway = self.make_gateway(budget)
        request = ModelRequest(tier="fast", messages=[{"role": "user", "content": "x"}],
                               input_labels=(OWNER_LABEL, SECRET))
        with pytest.raises(SecretInputRefused):
            await gateway.complete(A, request, purpose=purpose)
        assert budget.asked == []
