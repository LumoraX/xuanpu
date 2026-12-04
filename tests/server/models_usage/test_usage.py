"""用量账本、月上限与预算的测试。"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

import anyio
import pytest

from server.kernel.errors import InvalidRequestError
from server.kernel.models.budget_policy import state_of
from server.kernel.models.ports import UsagePurpose
from server.kernel.models.usage import CallRecord, Cap
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.models.budget_policy import MonthlyBudget
    from server.kernel.models.usage import UsageLedger
    from server.kernel.scope import Scope
    from server.kernel.storage.memory import MemoryStorage
    from tests.fakes.scheduler import FakeClock

pytestmark = pytest.mark.anyio

A = scope_for("own_a")
B = scope_for("own_b")


def call(cost: str | None, *, purpose: UsagePurpose = UsagePurpose.OWNER_TASK,
         tokens: tuple[int, int] = (100, 50)) -> CallRecord:
    """造一笔调用记录。"""
    return CallRecord(purpose=purpose, tier="fast", provider="p", model="m",
                      input_tokens=tokens[0], output_tokens=tokens[1], search_calls=0,
                      cost_estimate=None if cost is None else Decimal(cost), outcome="ok",
                      estimated=False, commission_id=None)


async def changes(storage: MemoryStorage, scope: Scope) -> list[tuple[str, str]]:
    """读出所有状态宣布（from, to）。"""
    events = await storage.read(scope, types=["usage.CapStateChanged"])
    return [(e.payload["from"], e.payload["to"]) for e in events]


def test_state_of_thresholds() -> None:
    """没上限正常；按美元或 token；到比例近、到上限超。"""
    usd = Cap(Decimal(10), "usd")
    assert state_of(spent_usd=Decimal(99), spent_tokens=0, cap=None) == "normal"
    assert state_of(spent_usd=Decimal("7.99"), spent_tokens=0, cap=usd) == "normal"
    assert state_of(spent_usd=Decimal(8), spent_tokens=0, cap=usd) == "near_cap"
    assert state_of(spent_usd=Decimal(10), spent_tokens=0, cap=usd) == "over_cap"
    tok = Cap(Decimal(1000), "tokens")
    assert state_of(spent_usd=Decimal(99), spent_tokens=800, cap=tok) == "near_cap"
    with pytest.raises(ValueError):
        Cap(Decimal(0), "usd")
    with pytest.raises(ValueError):
        Cap(Decimal(1), "usd", Decimal(1))


async def test_by_purpose_sums_to_totals(ledger: UsageLedger, storage: MemoryStorage) -> None:
    """每种用途各一次加一次搜索：分项之和等于合计，模型调用事件条数等于用途数。"""
    n = len(UsagePurpose)
    for purpose in UsagePurpose:
        await ledger.record_call(A, call("0.10", purpose=purpose))
    await ledger.record_search(A, purpose=UsagePurpose.OWNER_TASK, provider="tavily",
                               cost_estimate=Decimal("0.01"))
    data = await ledger.month(A)
    totals = data["totals"]
    assert totals["calls"] == n
    assert Decimal(totals["cost_estimate"]) == Decimal("0.10") * n + Decimal("0.01")
    assert data["search"] == {"calls": 1, "cost_estimate": "0.01"}
    for key in ("input_tokens", "output_tokens", "calls"):
        assert sum(v[key] for v in data["by_purpose"].values()) == totals[key]
    assert sum(Decimal(v["cost_estimate"]) for v in data["by_purpose"].values()) == \
        Decimal("0.10") * n + Decimal("0.01")
    assert set(data["by_purpose"]) == {p.value for p in UsagePurpose}
    assert len(await storage.read(A, types=["usage.ModelCalled"])) == n
    assert data["month"] == "2026-11" and data["timezone"] == "Asia/Shanghai"
    assert data["by_day"][0]["date"] == "2026-11-20" and data["priced"] is True
    assert data["cap"] is None and data["state"] == "normal"


async def test_near_cap_announced_once_then_over_cap(
        ledger: UsageLedger, budget: MonthlyBudget, storage: MemoryStorage) -> None:
    """快到上限只宣布一次，主动与查证停、其余放行；超上限再宣布一次，主人的事仍放行。"""
    await ledger.set_cap(A, Cap(Decimal(10), "usd", Decimal("0.8")))
    await ledger.record_call(A, call("7.9"))
    assert await budget.state(A) == "normal"
    await ledger.record_call(A, call("0.1"))
    assert await budget.state(A) == "near_cap"
    assert await changes(storage, A) == [("normal", "near_cap")]
    await ledger.record_call(A, call("0.5"))
    await ledger.record_call(A, call("0.5"))
    assert await changes(storage, A) == [("normal", "near_cap")]
    for purpose, allowed in [(UsagePurpose.PROACTIVE, False), (UsagePurpose.VERIFICATION, False),
                             (UsagePurpose.OWNER_TASK, True), (UsagePurpose.ONBOARDING, True),
                             (UsagePurpose.ARTISAN, True)]:
        assert (await budget.admit(A, purpose)).allowed is allowed, purpose
    await ledger.record_call(A, call("1.0"))
    assert await changes(storage, A) == [("normal", "near_cap"), ("near_cap", "over_cap")]
    verdict = await budget.admit(A, UsagePurpose.OWNER_TASK)
    assert verdict.allowed and verdict.state == "over_cap"
    assert "你交代的事照常办" in (await budget.admit(A, UsagePurpose.PROACTIVE)).reason


async def test_raising_cap_resumes_proactive(
        ledger: UsageLedger, budget: MonthlyBudget, storage: MemoryStorage) -> None:
    """抬高上限回到正常并宣布；降回去不再重复宣布 near_cap。"""
    await ledger.set_cap(A, Cap(Decimal(10), "usd"))
    await ledger.record_call(A, call("8.5"))
    assert await budget.state(A) == "near_cap"
    old = await ledger.set_cap(A, Cap(Decimal(20), "usd"))
    assert old == Cap(Decimal(10), "usd")
    assert await budget.state(A) == "normal"
    assert (await budget.admit(A, UsagePurpose.PROACTIVE)).allowed
    assert await changes(storage, A) == [("normal", "near_cap"), ("near_cap", "normal")]
    await ledger.set_cap(A, Cap(Decimal(10), "usd"))
    assert await budget.state(A) == "near_cap"
    assert len(await changes(storage, A)) == 2
    assert len(await storage.read(A, types=["usage.CapSet"])) == 2 + 1


async def test_month_boundary_follows_owner_timezone(
        ledger: UsageLedger, clock: FakeClock, budget: MonthlyBudget) -> None:
    """上海时区下，UTC 11-30 16:00 起算十二月，新月从头记。"""
    await ledger.set_cap(A, Cap(Decimal(10), "usd"))
    clock._now = datetime(2026, 11, 30, 15, 59, tzinfo=UTC)
    await ledger.record_call(A, call("9"))
    assert (await ledger.month(A))["month"] == "2026-11"
    assert await budget.state(A) == "near_cap"
    clock._now = datetime(2026, 11, 30, 16, 0, tzinfo=UTC)
    await ledger.record_call(A, call("1"))
    assert (await ledger.month_key(A)) == "2026-12"
    assert await budget.state(A) == "normal"
    assert (await ledger.month(A))["month"] == "2026-12"
    assert (await ledger.month(A))["totals"]["calls"] == 1
    assert (await ledger.month(A, "2026-11"))["totals"]["cost_estimate"] == "9"
    with pytest.raises(InvalidRequestError):
        await ledger.month(A, "2026-13")
    with pytest.raises(InvalidRequestError):
        await ledger.month(A, "nope")


async def test_token_cap_and_unpriced(ledger: UsageLedger) -> None:
    """token 上限按 token 算；没价格的调用让 priced 为假。"""
    await ledger.set_cap(A, Cap(Decimal(1000), "tokens"))
    await ledger.record_call(A, call(None, tokens=(600, 200)))
    assert await ledger.state(A) == "near_cap"
    data = await ledger.month(A)
    assert data["priced"] is False
    assert data["cap"] == {"amount": "1000", "unit": "tokens", "near_ratio": "0.8"}
    key, usd, tokens = await ledger.spent(A)
    assert (key, usd, tokens) == ("2026-11", Decimal(0), 800)


async def test_concurrent_calls_both_counted(ledger: UsageLedger) -> None:
    """并发两次记账，冲突重试后都算进去。"""
    async with anyio.create_task_group() as group:
        group.start_soon(ledger.record_call, A, call("0.1"))
        group.start_soon(ledger.record_call, A, call("0.2"))
    data = await ledger.month(A)
    assert data["totals"]["calls"] == 2 and data["totals"]["cost_estimate"] == "0.3"


async def test_owner_isolation(ledger: UsageLedger, budget: MonthlyBudget) -> None:
    """A 的用量与上限 B 看不到。"""
    await ledger.set_cap(A, Cap(Decimal(1), "usd"))
    await ledger.record_call(A, call("5"))
    assert await budget.state(A) == "over_cap"
    assert await budget.state(B) == "normal"
    assert (await ledger.month(B))["totals"]["calls"] == 0
    assert await ledger.cap(B) is None


async def test_search_requires_positive_calls(ledger: UsageLedger) -> None:
    """搜索次数不是正数抛 ValueError。"""
    with pytest.raises(ValueError):
        await ledger.record_search(A, purpose=UsagePurpose.OWNER_TASK, provider="t",
                                   calls=0, cost_estimate=None)


async def test_exhausted_conflicts_keep_event_and_warn(
        ledger: UsageLedger, storage: MemoryStorage, monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture) -> None:
    """五次都冲突：汇总少一笔，但事件仍记下，日志写明主人与月份。"""
    from server.kernel.storage.ports import VersionConflict

    async def always_conflict(*args: object, **kwargs: object) -> None:
        """模拟月度文档一直被别人抢先改。"""
        raise VersionConflict("冲突")

    monkeypatch.setattr(ledger, "_update_month", always_conflict)
    with caplog.at_level("WARNING"):
        await ledger.record_call(A, call("1"))
    assert len(await storage.read(A, types=["usage.ModelCalled"])) == 1
    assert "own_a" in caplog.text and "2026-11" in caplog.text
    monkeypatch.undo()
    assert (await ledger.month(A))["totals"]["calls"] == 0


async def test_model_search_calls_counted(ledger: UsageLedger) -> None:
    """模型自带搜索的次数计入 ``search.calls``，花费留在调用里、不重复计入搜索花费。"""
    record = CallRecord(purpose=UsagePurpose.OWNER_TASK, tier="fast", provider="openai",
                        model="m", input_tokens=10, output_tokens=5, search_calls=2,
                        cost_estimate=Decimal("0.02"), outcome="ok", estimated=False,
                        commission_id=None)
    await ledger.record_call(A, record)
    data = await ledger.month(A)
    assert data["search"] == {"calls": 2, "cost_estimate": "0"}
    assert data["totals"]["calls"] == 1 and data["totals"]["cost_estimate"] == "0.02"


async def test_month_doc_missing_purpose_bucket(ledger: UsageLedger,
                                                storage: MemoryStorage) -> None:
    """用途只增不删：旧月度文档里还没有某个用途的桶时，记账补上，查询照样给全部用途。"""
    await ledger.record_call(A, call("0.1"))
    doc = await storage.documents.get(A, "usage.month", "2026-11")
    assert doc is not None
    old = {**doc.body, "by_purpose": {k: v for k, v in doc.body["by_purpose"].items()
                                      if k != "onboarding"}}
    async with storage.unit_of_work(A) as uow:
        await uow.documents.put(A, "usage.month", "2026-11", old, label=doc.label,
                                expected_version=doc.version)
    data = await ledger.month(A)
    assert set(data["by_purpose"]) == {p.value for p in UsagePurpose}
    assert data["by_purpose"]["onboarding"]["calls"] == 0
    await ledger.record_call(A, call("0.2", purpose=UsagePurpose.ONBOARDING))
    await ledger.record_search(A, purpose=UsagePurpose.ONBOARDING, provider="p",
                               cost_estimate=Decimal("0.01"))
    data = await ledger.month(A)
    assert data["by_purpose"]["onboarding"]["calls"] == 1
    assert data["by_purpose"]["onboarding"]["cost_estimate"] == "0.21"
