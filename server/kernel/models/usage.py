"""用量账本：按主人时区的自然月汇总模型与搜索用量，管月上限与状态宣布（规范第 5.4、5.5 节）。

存储：集合 ``usage.cap``（id ``current``）放月上限；集合 ``usage.month``（id ``YYYY-MM``）
放当月汇总。
一次调用或搜索在一个事务里读改写月度文档（乐观锁）、追加事件；版本冲突重试 5 次，仍冲突就只追加
事件并记一条警告（汇总会少这一次，事件日志里仍有，可重算）。状态跨阈值时追加 ``CapStateChanged``：
变回 ``normal``、或变到本月还没宣布过的 ``near_cap`` / ``over_cap`` 才宣布，
同一状态一个月只宣布一次。
"""

from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— UsageLedger 构造签名在运行时被解析
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

import server.kernel.models.events  # noqa: F401 —— 导入即登记事件模型
from server.kernel.errors import InvalidRequestError
from server.kernel.models.budget_policy import state_of
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.models.ports import BudgetState
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage, UnitOfWork

logger = logging.getLogger(__name__)

CapUnit = Literal["usd", "tokens"]
Outcome = Literal["ok", "failed", "cancelled"]

_CAP = "usage.cap"
_MONTH = "usage.month"
_ATTEMPTS = 5
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


@dataclass(frozen=True)
class Cap:
    """月上限：``amount`` 是美元或 token 数，到 ``near_ratio`` 比例时算「快到上限」。"""

    amount: Decimal
    unit: CapUnit
    near_ratio: Decimal = Decimal("0.8")

    def __post_init__(self) -> None:
        """金额要为正，提醒比例要在 0 与 1 之间（不含）。"""
        if self.amount <= 0:
            raise ValueError("月上限要大于 0")
        if not Decimal(0) < self.near_ratio < Decimal(1):
            raise ValueError("提醒比例要在 0 与 1 之间")


@dataclass(frozen=True)
class CallRecord:
    """一次模型调用的记账内容；``cost_estimate`` 为 None 表示没有价格。"""

    purpose: UsagePurpose
    tier: str
    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    search_calls: int
    cost_estimate: Decimal | None
    outcome: Outcome
    estimated: bool
    commission_id: str | None


def _money(value: Decimal) -> str:
    """金额写成不带指数的字符串。"""
    return format(value, "f")


def _bucket() -> dict[str, Any]:
    """一个空的汇总桶。"""
    return {"input_tokens": 0, "output_tokens": 0, "calls": 0, "cost": "0"}


def _add(bucket: dict[str, Any], *, tokens_in: int, tokens_out: int, calls: int,
         cost: Decimal) -> None:
    """把一笔加进汇总桶。"""
    bucket["input_tokens"] += tokens_in
    bucket["output_tokens"] += tokens_out
    bucket["calls"] += calls
    bucket["cost"] = _money(Decimal(bucket["cost"]) + cost)


def _empty_month(month: str) -> dict[str, Any]:
    """新月份的空文档。"""
    return {"month": month, "state": "normal", "announced": [], "totals": _bucket(),
            "by_purpose": {p.value: _bucket() for p in UsagePurpose},
            "search": {"calls": 0, "cost": "0"}, "by_day": {}, "unpriced": 0}


def _purpose_bucket(body: dict[str, Any], purpose: UsagePurpose) -> dict[str, Any]:
    """月度文档里某用途的汇总桶；用途只增不删，旧文档里还没有的就补一个空桶。"""
    bucket: dict[str, Any] = body["by_purpose"].setdefault(purpose.value, _bucket())
    return bucket


def _book_call(body: dict[str, Any], record: CallRecord, day: str) -> None:
    """把一次模型调用记进月度文档。

    模型自带搜索的次数也计入 ``search.calls``；它的花费已含在这次调用的 ``cost_estimate`` 里
    （``estimate_cost`` 一并算了），不再重复计入 ``search.cost``。
    """
    cost = record.cost_estimate or Decimal(0)
    for bucket in (body["totals"], _purpose_bucket(body, record.purpose),
                   body["by_day"].setdefault(day, _bucket())):
        _add(bucket, tokens_in=record.input_tokens, tokens_out=record.output_tokens, calls=1,
             cost=cost)
    body["search"]["calls"] += record.search_calls
    if record.cost_estimate is None:
        body["unpriced"] += 1


def _book_search(body: dict[str, Any], purpose: UsagePurpose, calls: int, cost: Decimal | None,
                 day: str) -> None:
    """把搜索记进月度文档：花费计入合计，次数单列，不算模型调用。"""
    spend = cost or Decimal(0)
    for bucket in (body["totals"], _purpose_bucket(body, purpose),
                   body["by_day"].setdefault(day, _bucket())):
        _add(bucket, tokens_in=0, tokens_out=0, calls=0, cost=spend)
    body["search"]["calls"] += calls
    body["search"]["cost"] = _money(Decimal(body["search"]["cost"]) + spend)
    if cost is None:
        body["unpriced"] += 1


def _cap_from(body: dict[str, Any] | None) -> Cap | None:
    """从上限文档还原上限。"""
    if body is None:
        return None
    return Cap(Decimal(body["amount"]), body["unit"], Decimal(body["near_ratio"]))


def _tokens(body: dict[str, Any]) -> int:
    """月度文档里的 token 合计。"""
    return int(body["totals"]["input_tokens"]) + int(body["totals"]["output_tokens"])


def _settle(body: dict[str, Any], cap: Cap | None) -> dict[str, Any] | None:
    """按当前用量与上限重算状态，改 ``body``；该宣布时返回 ``CapStateChanged`` 的 payload。"""
    spent_usd, tokens = Decimal(body["totals"]["cost"]), _tokens(body)
    new = state_of(spent_usd=spent_usd, spent_tokens=tokens, cap=cap)
    old = body["state"]
    if new == old:
        return None
    body["state"] = new
    if new != "normal":
        if new in body["announced"]:
            return None
        body["announced"].append(new)
    spent = str(tokens) if cap is not None and cap.unit == "tokens" else _money(spent_usd)
    return {"from": old, "to": new, "month": body["month"], "spent": spent,
            "cap": "0" if cap is None else _money(cap.amount)}


def _totals_view(bucket: dict[str, Any]) -> dict[str, Any]:
    """汇总桶的 HTTP 形状。"""
    return {"input_tokens": bucket["input_tokens"], "output_tokens": bucket["output_tokens"],
            "calls": bucket["calls"], "cost_estimate": bucket["cost"]}


class UsageLedger:
    """用量账本：记调用与搜索、管月上限、给出本月汇总与状态。"""

    def __init__(self, storage: Storage, profiles: OwnerProfiles, *,
                 clock: Callable[[], datetime]) -> None:
        """存储、主人资料（取时区）与时钟（须返回带时区的时间）。"""
        self._storage = storage
        self._profiles = profiles
        self._clock = clock

    async def _local_now(self, scope: Scope, at: datetime | None = None) -> tuple[datetime, str]:
        """主人时区的当前时间与时区名。"""
        zone = (await self._profiles.profile(scope)).timezone
        return (at or self._clock()).astimezone(ZoneInfo(zone)), zone

    async def month_key(self, scope: Scope, at: datetime | None = None) -> str:
        """主人时区的 ``YYYY-MM``；``at`` 不给就是现在。"""
        local, _ = await self._local_now(scope, at)
        return local.strftime("%Y-%m")

    async def cap(self, scope: Scope) -> Cap | None:
        """当前的月上限；没设返回 None。"""
        return _cap_from(await self._read_cap_body(scope))

    async def _read_cap_body(self, scope: Scope) -> dict[str, Any] | None:
        """读上限文档的内容。"""
        doc = await self._storage.documents.get(scope, _CAP, "current")
        return None if doc is None else doc.body

    async def _retry(self, attempt: Callable[[], Any]) -> bool:
        """最多试 ``_ATTEMPTS`` 次，遇版本冲突重试；成功返回真，次次冲突返回假。"""
        for _ in range(_ATTEMPTS):
            try:
                await attempt()
            except VersionConflict:
                continue
            return True
        return False

    async def _update_month(self, uow: UnitOfWork, scope: Scope, key: str, cap: Cap | None,
                            mutate: Callable[[dict[str, Any]], None] | None) -> None:
        """事务里读改写月度文档，状态跨阈值时追加宣布事件；没变化且文档不存在就不写。"""
        doc = await uow.documents.get(scope, _MONTH, key)
        body = copy.deepcopy(doc.body) if doc is not None else _empty_month(key)
        if mutate is not None:
            mutate(body)
        change = _settle(body, cap)
        if doc is not None or mutate is not None or change is not None:
            await uow.documents.put(scope, _MONTH, key, body, label=OWNER_LABEL,
                                    expected_version=None if doc is None else doc.version)
        if change is not None:
            uow.events.append("usage.CapStateChanged", change, label=OWNER_LABEL)

    async def _book(self, scope: Scope, key: str, mutate: Callable[[dict[str, Any]], None],
                    event: tuple[str, dict[str, Any], str | None]) -> None:
        """记一笔：改月度文档并追加事件；5 次都冲突就只追加事件并警告。"""
        etype, payload, commission_id = event

        async def attempt() -> None:
            """一次事务。"""
            async with self._storage.unit_of_work(scope) as uow:
                cap_doc = await uow.documents.get(scope, _CAP, "current")
                cap = _cap_from(None if cap_doc is None else cap_doc.body)
                await self._update_month(uow, scope, key, cap, mutate)
                uow.events.append(etype, payload, label=OWNER_LABEL, commission_id=commission_id)

        if await self._retry(attempt):
            return
        logger.warning("用量汇总连续 %d 次版本冲突，本月汇总少记一笔：owner=%s month=%s",
                       _ATTEMPTS, scope.owner_id, key)
        async with self._storage.unit_of_work(scope) as uow:
            uow.events.append(etype, payload, label=OWNER_LABEL, commission_id=commission_id)

    async def record_call(self, scope: Scope, record: CallRecord) -> None:
        """记一次模型调用。"""
        local, _ = await self._local_now(scope)
        payload = {"purpose": record.purpose.value, "tier": record.tier,
                   "provider": record.provider, "model": record.model,
                   "input_tokens": record.input_tokens, "output_tokens": record.output_tokens,
                   "search_calls": record.search_calls,
                   "cost_estimate": None if record.cost_estimate is None
                   else _money(record.cost_estimate),
                   "priced": record.cost_estimate is not None, "estimated": record.estimated,
                   "outcome": record.outcome, "commission_id": record.commission_id}
        day = local.strftime("%Y-%m-%d")
        await self._book(scope, local.strftime("%Y-%m"),
                         lambda body: _book_call(body, record, day),
                         ("usage.ModelCalled", payload, record.commission_id))

    async def record_search(self, scope: Scope, *, purpose: UsagePurpose, provider: str,
                            calls: int = 1, cost_estimate: Decimal | None,
                            commission_id: str | None = None) -> None:
        """记一次（或几次）独立搜索；次数不是正数抛 ``ValueError``。"""
        if calls < 1:
            raise ValueError("搜索次数要是正数")
        local, _ = await self._local_now(scope)
        payload = {"purpose": purpose.value, "provider": provider, "calls": calls,
                   "cost_estimate": None if cost_estimate is None else _money(cost_estimate),
                   "commission_id": commission_id}
        day = local.strftime("%Y-%m-%d")
        await self._book(scope, local.strftime("%Y-%m"),
                         lambda body: _book_search(body, purpose, calls, cost_estimate, day),
                         ("usage.SearchRecorded", payload, commission_id))

    async def set_cap(self, scope: Scope, cap: Cap | None) -> Cap | None:
        """设、改或去掉月上限，返回旧的；同一事务里按新上限重算本月状态。

        连续版本冲突时抛 ``VersionConflict``（设上限是主人的明确操作，不能悄悄丢）。
        """
        key = await self.month_key(scope)
        old: list[Cap | None] = [None]

        async def attempt() -> None:
            """一次事务。"""
            async with self._storage.unit_of_work(scope) as uow:
                doc = await uow.documents.get(scope, _CAP, "current")
                old[0] = _cap_from(None if doc is None else doc.body)
                await self._write_cap(uow, scope, doc, cap)
                await self._update_month(uow, scope, key, cap, None)

        if not await self._retry(attempt):
            raise VersionConflict("月上限被同时修改，请重试")
        return old[0]

    async def _write_cap(self, uow: UnitOfWork, scope: Scope, doc: Any, cap: Cap | None) -> None:
        """写（或删）上限文档并追加 ``CapSet``。"""
        if cap is None:
            if doc is not None:
                await uow.documents.delete(scope, _CAP, "current", expected_version=doc.version)
            uow.events.append("usage.CapSet", {"amount": None, "unit": None, "near_ratio": None},
                              label=OWNER_LABEL)
            return
        body = {"amount": _money(cap.amount), "unit": cap.unit,
                "near_ratio": _money(cap.near_ratio)}
        await uow.documents.put(scope, _CAP, "current", body, label=OWNER_LABEL,
                                expected_version=None if doc is None else doc.version)
        uow.events.append("usage.CapSet", body, label=OWNER_LABEL)

    async def _month_body(self, scope: Scope, key: str) -> dict[str, Any]:
        """读月度文档；没有就是空的。"""
        doc = await self._storage.documents.get(scope, _MONTH, key)
        return _empty_month(key) if doc is None else doc.body

    async def spent(self, scope: Scope) -> tuple[str, Decimal, int]:
        """当月 key、已花美元、已用 token。"""
        key = await self.month_key(scope)
        body = await self._month_body(scope, key)
        return key, Decimal(body["totals"]["cost"]), _tokens(body)

    async def state(self, scope: Scope) -> BudgetState:
        """本月用量的状态（按当前上限现算，不依赖已存的状态）。"""
        _, usd, tokens = await self.spent(scope)
        return state_of(spent_usd=usd, spent_tokens=tokens, cap=await self.cap(scope))

    async def month(self, scope: Scope, month: str | None = None) -> dict[str, Any]:
        """某月的汇总（HTTP 形状）；``month`` 不给是本月，格式不对抛 ``InvalidRequestError``。"""
        if month is not None and not _MONTH_RE.fullmatch(month):
            raise InvalidRequestError("月份要写成 YYYY-MM")
        key = month or await self.month_key(scope)
        _, zone = await self._local_now(scope)
        body = await self._month_body(scope, key)
        cap = await self.cap(scope)
        return {
            "month": key, "timezone": zone, "state": body["state"],
            "cap": None if cap is None else {"amount": _money(cap.amount), "unit": cap.unit,
                                              "near_ratio": _money(cap.near_ratio)},
            "totals": _totals_view(body["totals"]),
            # 用途只增不删：旧文档里没有的用途给空桶，总是给出全部当前用途
            "by_purpose": {p.value: _totals_view(body["by_purpose"].get(p.value, _bucket()))
                           for p in UsagePurpose},
            "search": {"calls": body["search"]["calls"], "cost_estimate": body["search"]["cost"]},
            "by_day": [{"date": d, **_totals_view(body["by_day"][d])}
                       for d in sorted(body["by_day"])],
            "priced": body["unpriced"] == 0,
        }


class LedgerMeter:
    """``UsageMeter`` 的真实现：搜索计量记进用量账本。"""

    def __init__(self, ledger: UsageLedger) -> None:
        """依赖用量账本。"""
        self._ledger = ledger

    async def record_search(self, scope: Scope, *, purpose: UsagePurpose, provider: str,
                            calls: int = 1, cost_estimate: Decimal | None,
                            commission_id: str | None = None) -> None:
        """转给账本。"""
        await self._ledger.record_search(scope, purpose=purpose, provider=provider, calls=calls,
                                         cost_estimate=cost_estimate, commission_id=commission_id)
