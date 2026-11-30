"""模型网关与用量端口的契约测试（规范第 7.2 节）：假实现 ``ScriptedModel``、``FakeBudget``、``FakeMeter``。"""

from __future__ import annotations

import typing
from decimal import Decimal

import pytest

from server.kernel.models.ports import (
    BudgetExceeded,
    ModelError,
    ModelKeyRejected,
    ModelNotConfigured,
    ModelProviderUnavailable,
    ModelRequest,
    ProviderInfo,
    UsagePurpose,
    WebSearchUnsupported,
)
from tests.fakes.models import UNCONFIGURED, FakeBudget, FakeMeter, ScriptedModel, reply
from tests.fakes.scope import scope_for

A = scope_for("own_a")
ASK = ModelRequest(tier="fast", messages=[{"role": "user", "content": "你好"}])


@pytest.mark.parametrize(("state", "stopped"), [
    ("normal", set()),
    ("near_cap", {UsagePurpose.PROACTIVE, UsagePurpose.VERIFICATION}),
    ("over_cap", {UsagePurpose.PROACTIVE, UsagePurpose.VERIFICATION}),
])
async def test_budget_admit_by_purpose(state: typing.Any, stopped: set[UsagePurpose]) -> None:
    """快到上限起只停主动工作与查证；主人交代的事、匠人、引导永远放行。"""
    budget = FakeBudget(state)
    assert await budget.state(A) == state
    for purpose in UsagePurpose:
        verdict = await budget.admit(A, purpose)
        assert verdict.allowed is (purpose not in stopped), purpose
        assert verdict.state == state
        assert verdict.reason


async def test_provider_unconfigured_does_not_raise() -> None:
    """没配密钥：``provider()`` 照常返回 ``configured=False``；``complete`` 才抛 ``ModelNotConfigured``。"""
    model = ScriptedModel([reply("不会到这")], provider_info=UNCONFIGURED)
    info = await model.provider(A)
    assert info.configured is False
    assert info.key_hint is None
    with pytest.raises(ModelNotConfigured):
        await model.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)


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


async def test_scripted_model_checks_budget_and_web_search() -> None:
    """预算不放行抛 ``BudgetExceeded(state)``；要联网搜索而服务商不支持抛 ``WebSearchUnsupported``。"""
    model = ScriptedModel([reply("好")], budget=FakeBudget("near_cap"))
    with pytest.raises(BudgetExceeded) as caught:
        await model.complete(A, ASK, purpose=UsagePurpose.PROACTIVE)
    assert caught.value.state == "near_cap"
    assert (await model.complete(A, ASK, purpose=UsagePurpose.OWNER_TASK)).text == "好"
    no_search = ScriptedModel([reply("好")], provider_info=ProviderInfo(
        configured=True, provider="p", display_name="P", models={"fast": "m"},
        supports_web_search=False, key_hint="sk-…1234", base_url_host="api.example.com"))
    with pytest.raises(WebSearchUnsupported):
        await no_search.complete(A, ModelRequest(tier="fast", messages=[], web_search=True),
                                 purpose=UsagePurpose.OWNER_TASK)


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
