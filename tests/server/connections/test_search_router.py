"""``RoutedWebSearch``：设置、路由、过闸、计量。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.gated import GateCall, GateDenied
from server.contexts.connections.application.guard import ConnectionGuard
from server.contexts.connections.application.search import RoutedWebSearch
from server.contexts.connections.domain.models import Connection, SearchSettings
from server.contexts.connections.domain.rules import capabilities_for
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget, FakeMeter
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeWebSearch

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from tests.server.connections.conftest import World

DOCS = ConnectionDocuments()
T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
OWNER = scope_for("own_a")
BUTLER = scope_for("own_a", Actor("butler", "butler"))


class _Clock:
    """FakeWebSearch 要的时钟。"""

    now = T0


class Rig:
    """装好的搜索路由与它的假件。"""

    def __init__(self, world: World, budget: FakeBudget) -> None:
        """接上两个假搜索、闸门与计量。"""
        self.world = world
        self.gate = TableGate(budget)
        guard = ConnectionGuard(storage=lambda: world.storage, tokens=world.tokens,
                                clock=world.clock)
        self.model = FakeWebSearch({"天气": [("晴", "https://w.test")]}, clock=_Clock())
        self.key = FakeWebSearch({"天气": [("多云", "https://k.test")]}, clock=_Clock())
        self.meter = FakeMeter()
        self.router = RoutedWebSearch(
            storage=lambda: world.storage, model=self.model, key=self.key,
            call=GateCall(gate=lambda: self.gate, guard=guard), meter=lambda: self.meter)

    async def settings(self, scope: Scope, s: SearchSettings) -> None:
        """写搜索设置。"""
        async with self.world.storage.unit_of_work(scope) as uow:
            await DOCS.put_search(uow.documents, scope, s, expected_version=None)

    async def key_connection(self, scope: Scope) -> None:
        """建一个 search-key 连接。"""
        conn = Connection(
            id="con_key", provider="search-key", account="k", owner_external_ids=(),
            status="active", capabilities=capabilities_for(
                "search-key", frozenset({"search"}), frozenset({"search"})),
            granted_scopes=(), secret_refs=(), connected_at=T0, last_ok_at=None)
        async with self.world.storage.unit_of_work(scope) as uow:
            await DOCS.put_connection(uow.documents, scope, conn, expected_version=None)


async def test_default_is_model_on(world: World) -> None:
    """没有设置文档：走模型自带的搜索，过闸 SEARCH。"""
    rig = Rig(world, FakeBudget())
    out = await rig.router.search(OWNER, "天气", purpose=UsagePurpose.OWNER_TASK)
    assert [o.summary for o in out] == ["晴"] and rig.key.queries == []
    rec = next(iter(rig.gate.decisions.values()))
    assert rec.request.effect == EffectClass.SEARCH and rec.request.target is None
    assert rec.request.action == "connections.search.model.query"
    assert rec.request.purpose == UsagePurpose.OWNER_TASK and rec.request.change == "none"
    assert rec.request.summary == "联网搜索（查询 2 字）" and rec.outcome == "done"
    assert rig.meter.searches == []


async def test_off_raises_off(world: World) -> None:
    """设置关着：SearchUnavailable('off')，不过闸不出网。"""
    rig = Rig(world, FakeBudget())
    await rig.settings(OWNER, SearchSettings(enabled=False))
    with pytest.raises(SearchUnavailable) as info:
        await rig.router.search(OWNER, "天气", purpose=UsagePurpose.OWNER_TASK)
    assert info.value.reason == "off"
    assert rig.gate.decisions == {} and rig.model.queries == []


async def test_key_routes_and_meters(world: World) -> None:
    """选了 search-key：走 key，成功后记一笔计量。"""
    rig = Rig(world, FakeBudget())
    await rig.key_connection(OWNER)
    await rig.settings(OWNER, SearchSettings(provider="search-key"))
    out = await rig.router.search(BUTLER, "天气", purpose=UsagePurpose.PROACTIVE)
    assert [o.summary for o in out] == ["多云"] and rig.model.queries == []
    rec = next(iter(rig.gate.decisions.values()))
    assert rec.request.action == "connections.search.key.query" and rec.rule == "R7"
    [usage] = rig.meter.searches
    assert (usage.provider, usage.purpose, usage.cost_estimate) == (
        "search-key", UsagePurpose.PROACTIVE, None)


async def test_key_selected_but_missing_is_no_provider(world: World) -> None:
    """选了 search-key 却没有连接：no_provider，不过闸。"""
    rig = Rig(world, FakeBudget())
    await rig.settings(OWNER, SearchSettings(provider="search-key"))
    with pytest.raises(SearchUnavailable) as info:
        await rig.router.search(OWNER, "天气", purpose=UsagePurpose.OWNER_TASK)
    assert info.value.reason == "no_provider" and rig.gate.decisions == {}


async def test_gate_denied_on_budget(world: World) -> None:
    """预算到顶且是主动工作：GateDenied，inner 零次调用。"""
    rig = Rig(world, FakeBudget("over_cap"))
    with pytest.raises(GateDenied):
        await rig.router.search(OWNER, "天气", purpose=UsagePurpose.PROACTIVE)
    assert rig.model.queries == [] and rig.meter.searches == []


async def test_butler_search_with_external_labels_denied(world: World) -> None:
    """管家带外部标签搜：R2 拒，零次出网。"""
    rig = Rig(world, FakeBudget())
    with pytest.raises(GateDenied):
        await rig.router.search(BUTLER, "天气", purpose=UsagePurpose.OWNER_TASK,
                                labels=(EXTERNAL_LABEL,))
    assert [r.rule for r in rig.gate.decisions.values()] == ["R2"]
    assert rig.model.queries == []


async def test_butler_search_without_labels_allowed_empty_labels(world: World) -> None:
    """管家不带标签搜：放行，输入标签为空、来源 BUTLER_DRAFTED；主人搜是 OWNER_SAID。"""
    rig = Rig(world, FakeBudget())
    await rig.router.search(BUTLER, "天气", purpose=UsagePurpose.OWNER_TASK)
    await rig.router.search(OWNER, "天气", purpose=UsagePurpose.OWNER_TASK)
    butler, owner = rig.gate.decisions.values()
    assert butler.verdict == "allow" and butler.request.input_labels == ()
    assert butler.request.origin == Origin.BUTLER_DRAFTED
    assert owner.request.origin == Origin.OWNER_SAID
    assert owner.request.input_labels == (OWNER_LABEL,)


async def test_search_isolation_between_owners(world: World) -> None:
    """B 有 search-key 连接；A 选了 search-key 也只会得到 no_provider。"""
    rig = Rig(world, FakeBudget())
    other = scope_for("own_b")
    await rig.key_connection(other)
    await rig.settings(OWNER, SearchSettings(provider="search-key"))
    with pytest.raises(SearchUnavailable) as info:
        await rig.router.search(OWNER, "天气", purpose=UsagePurpose.OWNER_TASK)
    assert info.value.reason == "no_provider" and rig.key.queries == []
