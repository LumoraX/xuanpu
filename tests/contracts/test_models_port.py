"""模型网关与用量端口的契约测试（规范第 7.2 节）：假实现 ``ScriptedModel``、``FakeBudget``、``FakeMeter``。"""

from __future__ import annotations

import typing
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from server.kernel.models.ports import (
    BudgetExceeded,
    ModelError,
    ModelKeyRejected,
    ModelProviderUnavailable,
    ModelRequest,
    UsagePurpose,
)
from tests.contracts.models_suite import ModelGatewayContract, UsageBudgetContract
from tests.fakes.models import (
    CONFIGURED,
    UNCONFIGURED,
    FakeBudget,
    FakeMeter,
    ScriptedModel,
    reply,
)
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.models.ports import BudgetState, ModelGateway, UsageBudget

A = scope_for("own_a")
ASK = ModelRequest(tier="fast", messages=[{"role": "user", "content": "你好"}])


class TestFakeBudget(UsageBudgetContract):
    """``FakeBudget`` 过预算契约。"""

    async def make_budget(self, state: BudgetState) -> UsageBudget:
        """直接设状态。"""
        return FakeBudget(state)


class TestScriptedModel(ModelGatewayContract):
    """``ScriptedModel`` 过网关契约（脚本留空：这些用例都不该走到服务商）。"""

    def make_gateway(self, budget: UsageBudget, *, configured: bool = True,
                     web_search: bool = True) -> ModelGateway:
        """按开关拼服务商信息。"""
        info = UNCONFIGURED if not configured else replace(CONFIGURED,
                                                           supports_web_search=web_search)
        return ScriptedModel(budget=budget, provider_info=info)


async def test_scripted_model_replays_and_records() -> None:
    """按脚本回放，记下用途与委托号；用量与来源原样带回。"""
    model = ScriptedModel([reply("第一句", citations=("https://example.com",)),
                           lambda request: reply(f"收到 {len(request.messages)} 条")])
    first = await model.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK, commission_id="cm_1")
    assert first.text == "第一句"
    assert first.citations == ["https://example.com"]
    assert first.usage.cost_estimate == Decimal("0.001")
    second = await model.complete(A, ASK, purpose=UsagePurpose.ARTISAN)
    assert second.text == "收到 1 条"
    assert [(c.purpose, c.commission_id) for c in model.calls] == [
        (UsagePurpose.OWNER_TASK, "cm_1"), (UsagePurpose.ARTISAN, None)]
    with pytest.raises(AssertionError, match="脚本用完"):
        await model.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)


async def test_scripted_model_raises_scripted_errors() -> None:
    """脚本里的异常原样抛出；全部错误都是 ``ModelError``。"""
    model = ScriptedModel([ModelKeyRejected("密钥被拒"), ModelProviderUnavailable("挂了")])
    with pytest.raises(ModelKeyRejected):
        await model.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)
    with pytest.raises(ModelError):
        await model.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)


async def test_scripted_model_near_cap_still_serves_owner_task() -> None:
    """快到上限：主动工作被拒，主人交代的事照常回答。"""
    model = ScriptedModel([reply("好")], budget=FakeBudget("near_cap"))
    with pytest.raises(BudgetExceeded):
        await model.complete(A, ASK, purpose=UsagePurpose.PROACTIVE)
    assert (await model.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)).text == "好"
    assert [c.purpose for c in model.calls] == [UsagePurpose.OWNER_TASK]


async def test_fake_meter_records_search() -> None:
    """计量只记账；次数要是正数。"""
    meter = FakeMeter()
    await meter.record_search(A, purpose=UsagePurpose.VERIFICATION, provider="brave",
                              cost_estimate=Decimal("0.002"))
    assert meter.searches[0].calls == 1
    assert meter.searches[0].owner_id == "own_a"
    with pytest.raises(ValueError, match="正数"):
        await meter.record_search(A, purpose=UsagePurpose.VERIFICATION, provider="brave",
                                  calls=0, cost_estimate=None)


def test_model_request_type_hints_resolve() -> None:
    """值类型的标注在运行时能解析（组合根与表单导出要用）。"""
    hints = typing.get_type_hints(ModelRequest)
    assert "input_labels" in hints
