"""``GovernanceApi`` 的契约（规范第 7.7 节）：假实现与 L6 的真实现都过同一套。

用法：继承 ``GovernanceContract``，实现

- ``make_governance()``：造一个空的治理实现；
- ``seed_record(gov, scope, record)``、``seed_decision(gov, scope, decision)``：放进一条留痕、一件
  等定的事（真实现里它们来自闸门与留痕，协议里没有写入口）；
- ``undone(gov, scope)``：读回已撤回的 ``undo_id``。

本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from server.contexts.governance.api import PendingDecision, Record
from server.kernel.commands import CommandResult
from server.kernel.errors import NotFoundError
from server.kernel.scope import Actor
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.contexts.governance.api import GovernanceApi
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
BUTLER = Actor("butler", "butler")


class GovernanceContract:
    """``GovernanceApi`` 的契约用例。"""

    def make_governance(self) -> GovernanceApi:
        """造一个空的治理实现。"""
        raise NotImplementedError

    async def seed_record(self, gov: GovernanceApi, scope: Scope, record: Record) -> None:
        """放进一条留痕。"""
        raise NotImplementedError

    async def seed_decision(self, gov: GovernanceApi, scope: Scope,
                            decision: PendingDecision) -> None:
        """放进一件等定的事。"""
        raise NotImplementedError

    async def undone(self, gov: GovernanceApi, scope: Scope) -> set[str]:
        """已撤回的 ``undo_id``。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个新实现。"""
        self.gov = self.make_governance()

    async def _three(self) -> None:
        """放三条留痕：r0 最早，r1 与 r2 同一时刻。"""
        await self.seed_record(self.gov, A, Record("r0", T0, BUTLER, "act", "做了", "u0"))
        later = T0 + timedelta(minutes=1)
        await self.seed_record(self.gov, A, Record("r1", later, BUTLER, "act", "做了", "u1"))
        await self.seed_record(self.gov, A, Record("r2", later, BUTLER, "act", "做了", "u2"))

    async def test_records_newest_first_and_paging(self) -> None:
        """新的在前（时间相同按 id 倒序）；after 是上一页最后一条的 id；翻到底是空页。"""
        await self._three()
        first = await self.gov.records(A, limit=2)
        assert [r.id for r in first] == ["r2", "r1"]
        assert [r.id for r in await self.gov.records(A, after=first[-1].id, limit=2)] == ["r0"]
        assert await self.gov.records(A, after="r0") == []
        assert [r.id for r in await self.gov.records(A)] == ["r2", "r1", "r0"]

    async def test_unknown_after_raises(self) -> None:
        """不认识的 after 抛 NotFoundError。"""
        await self._three()
        with pytest.raises(NotFoundError):
            await self.gov.records(A, after="nope")

    async def test_undo_returns_command_result(self) -> None:
        """撤回交回 CommandResult（ok）并登记在案；不认识的 undo_id 抛 NotFoundError。"""
        await self._three()
        result = await self.gov.undo(A, "u1")
        assert isinstance(result, CommandResult) and result.ok
        assert await self.undone(self.gov, A) == {"u1"}
        with pytest.raises(NotFoundError):
            await self.gov.undo(A, "nope")

    async def test_pending_decisions(self) -> None:
        """等主人定的事按创建时间排。"""
        await self.seed_decision(self.gov, A, PendingDecision("d2", "后来的", T0 + timedelta(1),
                                                              "cm_1"))
        await self.seed_decision(self.gov, A, PendingDecision("d1", "要发邮件", T0, None))
        assert [d.decision_id for d in await self.gov.pending_decisions(A)] == ["d1", "d2"]

    async def test_record_additive_fields_default_none_and_round_trip(self) -> None:
        """``Record`` 新增的 effect、target、origin、outcome、decision_id 默认 None，给了就原样读回。"""
        plain = Record("r0", T0, BUTLER, "act", "做了", None)
        assert (plain.effect, plain.target, plain.origin, plain.outcome,
                plain.decision_id) == (None,) * 5
        full = Record("r1", T0, BUTLER, "act", "做了", None, "owner_domain", "self",
                      "owner_said", "done", "dec_1")
        await self.seed_record(self.gov, A, full)
        got = {r.id: r for r in await self.gov.records(A)}
        assert got["r1"].decision_id == "dec_1" and got["r1"].origin == "owner_said"
        assert got["r1"].effect == "owner_domain" and got["r1"].outcome == "done"

    async def test_isolates_owners(self) -> None:
        """主人 B 看不到主人 A 的待决与留痕，也撤不了，拿 A 的 id 翻页也不行。"""
        await self.seed_decision(self.gov, A, PendingDecision("d1", "要发邮件", T0, None))
        await self.seed_record(self.gov, A, Record("r0", T0, Actor("owner", "own_a"), "act",
                                                   "做了", "u0"))
        assert await self.gov.pending_decisions(B) == [] and await self.gov.records(B) == []
        with pytest.raises(NotFoundError):
            await self.gov.undo(B, "u0")
        with pytest.raises(NotFoundError):
            await self.gov.records(B, after="r0")
