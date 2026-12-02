"""``UsageMeter`` 的契约（规范第 7.2 节）：假实现与 L10 的账本计量都过同一套。

用法：实现 ``make_meter()`` 造计量，``searches(meter, scope)`` 读出某位主人记下的搜索
（用途、供应商、次数）。本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不单独收集。
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from server.kernel.models.ports import UsagePurpose
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.models.ports import UsageMeter
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")


class UsageMeterContract:
    """``UsageMeter`` 的契约用例。"""

    async def make_meter(self) -> UsageMeter:
        """造一个计量。"""
        raise NotImplementedError

    async def searches(self, meter: UsageMeter, scope: Scope) -> list[tuple[str, str, int]]:
        """读出 ``scope`` 主人记下的搜索：（用途，供应商，次数）。"""
        raise NotImplementedError

    async def test_record_and_isolation(self) -> None:
        """A 记两次搜索，A 读得到、B 读不到。"""
        meter = await self.make_meter()
        await meter.record_search(A, purpose=UsagePurpose.OWNER_TASK, provider="tavily",
                                  calls=2, cost_estimate=Decimal("0.02"))
        assert sum(n for _, _, n in await self.searches(meter, A)) == 2
        assert (await self.searches(meter, A))[0][:2] == ("owner_task", "tavily")
        assert await self.searches(meter, B) == []

    async def test_calls_must_be_positive(self) -> None:
        """次数不是正数抛 ``ValueError``。"""
        meter = await self.make_meter()
        with pytest.raises(ValueError):
            await meter.record_search(A, purpose=UsagePurpose.OWNER_TASK, provider="tavily",
                                      calls=0, cost_estimate=None)
