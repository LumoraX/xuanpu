"""闸门接线（设计稿第 6.1 节第 6、10 条）：真闸门 ``GovernedGate(table="v2")`` 接本线的
``GrantLookup``，R11 命中即放行、同一事务一条 ``GrantUsed`` 与一条用到记录；组合根段开着时交出
真实现、闸门现取得到；段关着什么都不登记。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

import pytest

from server.composition import compose_all, lane_modules
from server.contexts.governance.api import GrantsApi
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.grants.application.service import GrantsService
from server.contexts.steward.extensions import StewardExtension
from server.kernel.gate.ports import GrantLookup
from server.kernel.gate.seal import SealKey
from tests.fakes.models import FakeBudget
from tests.server.governance.grants.rig import BUTLER, T0, A, at, draft, make_rig, request
from tests.server.test_v2_wiring import FILLER, config

if TYPE_CHECKING:
    from tests.server.governance.grants.rig import GrantsRig

WINDOW = (at(2, 2), at(2, 3))


def gate_on(rig: GrantsRig) -> GovernedGate:
    """真闸门开第二版表，授权端口接真服务，与授权共用存储与时钟。"""
    return GovernedGate(storage=lambda: rig.storage, budget=FakeBudget,
                        clock=lambda: rig.clock.now, grants=lambda: rig.service,
                        table="v2", seal_key=SealKey())


async def test_r11_allows_and_records_in_same_transaction() -> None:
    """命中 → allow、basis=grant、grant_id 对；一条 GrantUsed、一条用到、uses_count=1。"""
    rig = make_rig()
    g = await rig.service.propose(BUTLER, draft())
    await rig.service.confirm(A, g.id)
    gate = gate_on(rig)
    decision = await gate.decide(request(window=WINDOW))
    assert (decision.verdict, decision.basis, decision.grant_id) == ("allow", "grant", g.id)
    assert g.summary in (decision.reason or "")
    used = await rig.events("governance.GrantUsed")
    assert [e.payload["decision_id"] for e in used] == [decision.decision_id]
    uses = await rig.service.uses(A, g.id)
    assert [u.decision_id for u in uses] == [decision.decision_id]
    assert (await rig.service.record(A, g.id)).uses_count == 1


async def test_r11_misses_fall_to_r12() -> None:
    """对方不在授权里、收回之后：停在门前等主人（R12），不记用到。"""
    rig = make_rig()
    g = await rig.service.propose(BUTLER, draft())
    await rig.service.confirm(A, g.id)
    gate = gate_on(rig)
    stranger = await gate.decide(request(cp=("fake.contact:9",)))
    assert stranger.verdict == "confirm" and stranger.basis is None
    await rig.service.revoke(A, g.id)
    after = await gate.decide(request())
    assert after.verdict == "confirm"
    assert await rig.events("governance.GrantUsed") == []


async def test_revoke_between_match_and_mark_used_lands_r12() -> None:
    """``match`` 之后、判定事务之前被收回：``mark_used`` 交回假，闸门改判 R12、不记用到。"""
    rig = make_rig()
    g = await rig.service.propose(BUTLER, draft())
    await rig.service.confirm(A, g.id)
    real_match = rig.service.match

    async def match_then_revoke(req, *, now):  # type: ignore[no-untyped-def]
        """先照常命中，再让主人收回。"""
        found = await real_match(req, now=now)
        await rig.service.revoke(A, g.id)
        return found

    rig.service.match = match_then_revoke  # type: ignore[method-assign]
    decision = await gate_on(rig).decide(request())
    assert decision.verdict == "confirm" and decision.wait_until is None
    assert await rig.service.uses(A, g.id) == []


def test_composition_provides_real_lookup_to_gate(caplog: pytest.LogCaptureFixture) -> None:
    """段开着：组合根交出同一个 ``GrantsService`` 作 ``GrantsApi`` 与 ``GrantLookup``，
    不再有「grants 段开着但没有 GrantLookup 实现」的 WARNING；登记了命令与扩展。"""
    with caplog.at_level(logging.WARNING):
        composer = compose_all(config(v2=True), modules=[*lane_modules(), FILLER])
    ports = composer.ports()
    assert isinstance(ports[GrantLookup], GrantsService)
    assert ports[GrantsApi] is ports[GrantLookup]
    assert not [r for r in caplog.records if "GrantLookup" in r.getMessage()]
    assert {"grants.create", "grants.propose", "grants.confirm"} <= set(composer.commands())
    assert {"grants.list", "grants.uses"} <= set(composer.queries())
    names = [cast("StewardExtension", e).name
             for e in composer.extensions(StewardExtension)]  # type: ignore[type-abstract]
    assert "grants" in names


@pytest.mark.parametrize("cfg", [{"v2": False}, {"v2": True, "grants": False}])
def test_off_registers_nothing(cfg: dict[str, bool]) -> None:
    """第二版或本段关着：命令、查询、端口、扩展都没有。"""
    composer = compose_all(config(**cfg), modules=[*lane_modules(), FILLER])
    assert not [c for c in composer.commands() if c.startswith("grants.")]
    assert not [q for q in composer.queries() if q.startswith("grants.")]
    assert not isinstance(composer.ports().get(GrantLookup), GrantsService)
    names = [cast("StewardExtension", e).name
             for e in composer.extensions(StewardExtension)]  # type: ignore[type-abstract]
    assert "grants" not in names


async def test_t0_unused() -> None:
    """时钟起点与装配一致（防止装配改了起点而用例没跟上）。"""
    assert make_rig().now == T0
