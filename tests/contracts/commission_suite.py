"""``CommissionApi`` 的契约（规范第 7.7 节，委托的状态迁移表）：假实现与 L8 的真实现都过同一套。

用法：继承 ``CommissionContract``，实现 ``make_commission(clock)``（时钟返回带时区的当前时间）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.contexts.steward.commission.api import Blocker, CommissionStep
from server.kernel.errors import ConflictError, NotFoundError
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.steward.commission.api import CommissionApi

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
BLOCKER = Blocker("缺证件", ("改天",), "护照号")
DISPATCHED, PROGRESS, ACCEPTED = (CommissionStep(k, "步")  # type: ignore[arg-type]
                                  for k in ("dispatched", "progress", "accepted"))


class CommissionContract:
    """``CommissionApi`` 的契约用例。"""

    def make_commission(self, clock: Callable[[], datetime]) -> CommissionApi:
        """造一个空的委托实现。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个新实现，时钟停在 ``T0``。"""
        self.cm = self.make_commission(lambda: T0)

    async def test_get_and_open_list(self) -> None:
        """get 取得到；收口后不在 open_commissions 里；卡住再前进会解开。"""
        one = await self.cm.open(A, "订机票", source_message_id="msg_1")
        two = await self.cm.open(A, "写周报", source_message_id="msg_2")
        assert one.state == "opened" and one.source_message_id == "msg_1"
        assert await self.cm.get(A, "nope") is None
        assert (await self.cm.advance(A, one.id, DISPATCHED)).state == "dispatched"
        blocked = await self.cm.block(A, one.id, BLOCKER)
        assert blocked.state == "blocked" and blocked.blocker == BLOCKER
        resumed = await self.cm.advance(A, one.id, PROGRESS)
        assert resumed.state == "dispatched" and resumed.blocker is None
        assert resumed.last_step == PROGRESS
        closed = await self.cm.close(A, one.id, "已订")
        assert (closed.state, closed.outcome) == ("closed", "已订")
        assert [c.id for c in await self.cm.open_commissions(A)] == [two.id]
        assert await self.cm.get(A, one.id) is not None

    async def test_transition_table(self) -> None:
        """转换表每一行：合法的走得通，不合法的抛 ConflictError，closed 是终态。"""
        c1 = await self.cm.open(A, "x", source_message_id="m")
        with pytest.raises(ConflictError):  # opened 不能直接 accepted
            await self.cm.advance(A, c1.id, ACCEPTED)
        assert (await self.cm.advance(A, c1.id, PROGRESS)).state == "opened"  # progress 保持状态
        assert (await self.cm.advance(A, c1.id, DISPATCHED)).state == "dispatched"
        with pytest.raises(ConflictError):  # dispatched 不能再 dispatched
            await self.cm.advance(A, c1.id, DISPATCHED)
        assert (await self.cm.block(A, c1.id, BLOCKER)).state == "blocked"
        with pytest.raises(ConflictError):  # blocked 不能再 block，也不能 accepted
            await self.cm.block(A, c1.id, BLOCKER)
        with pytest.raises(ConflictError):
            await self.cm.advance(A, c1.id, ACCEPTED)
        unblocked = await self.cm.advance(A, c1.id, DISPATCHED)  # blocked → dispatched，清卡点
        assert unblocked.state == "dispatched" and unblocked.blocker is None
        assert (await self.cm.advance(A, c1.id, ACCEPTED)).state == "accepted"
        with pytest.raises(ConflictError):  # accepted 不能卡住
            await self.cm.block(A, c1.id, BLOCKER)
        assert (await self.cm.close(A, c1.id, "完成")).state == "closed"
        for op in (self.cm.advance(A, c1.id, PROGRESS), self.cm.block(A, c1.id, BLOCKER),
                   self.cm.close(A, c1.id, "再")):
            with pytest.raises(ConflictError):
                await op

        c2 = await self.cm.open(A, "y", source_message_id="m")  # opened 可直接 block 与 close
        assert (await self.cm.block(A, c2.id, BLOCKER)).state == "blocked"
        assert (await self.cm.advance(A, c2.id, PROGRESS)).state == "dispatched"
        assert (await self.cm.close(A, c2.id, "弃")).state == "closed"

    async def test_isolates_owners(self) -> None:
        """主人 B 取不到也推不动主人 A 的委托。"""
        one = await self.cm.open(A, "x", source_message_id="m")
        assert await self.cm.get(B, one.id) is None and await self.cm.open_commissions(B) == []
        with pytest.raises(NotFoundError):
            await self.cm.close(B, one.id, "越权")
        with pytest.raises(NotFoundError):
            await self.cm.advance(B, one.id, DISPATCHED)
