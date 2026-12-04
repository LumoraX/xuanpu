"""「等我」的读面（W3-0 契约稿第 10.3 节）：``pending_decisions`` 的新键、留痕的依据、概览的 ``due_at``。

第二版关着时每项恰好四个键、``GET /v2/decisions`` 的形状逐字不变；开着时每项多五个键，总在。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from server.composition import Composer, gate, import_event_modules
from server.contexts.experience.overview import OverviewService
from server.contexts.governance import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.governance.api import PendingDecision
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.application.governance_service import GovernanceService
from server.contexts.governance.application.undo_service import GovernedUndo
from server.contexts.governance.domain.models import stamp
from server.contexts.governance.forms import NoParams, query_specs
from server.contexts.steward.commission.application.service import CommissionService
from server.kernel.commands import InMemoryCommandBus
from server.kernel.config import ServerConfig
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    Gate,
    GateFacts,
    GateRequest,
    Origin,
    SilencePlan,
)
from server.kernel.gate.seal import SealKey
from server.kernel.scope import OWNER_LABEL, Actor
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.gate_suite import req
from tests.fakes import composition_filler
from tests.fakes.agenda import FakeAgenda
from tests.fakes.gate import FakeSilence, TableGate
from tests.fakes.governance import FakeGovernance
from tests.fakes.models import FakeBudget
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock, FakeScheduler
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
PLAN = SilencePlan(wait_until=T + timedelta(hours=24), remind_at=T + timedelta(hours=22))
FACTS = GateFacts(counterparty=(Counterparty("c:zhou", "老周"),), content=("周五可以",),
                  channel="message")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
OWNER = scope_for("own_a")
V1_KEYS = {"decision_id", "summary", "created_at", "commission_id"}
V2_KEYS = V1_KEYS | {"wait_until", "on_silence", "basis", "draft_ref", "action"}


class Rig:
    """开第二版表的真闸门、治理入口与内存存储；时钟从 ``T`` 起可拨。"""

    def __init__(self) -> None:
        """造齐。"""
        self.clock = FakeClock(T)
        now = lambda: self.clock.now  # noqa: E731
        self.storage = MemoryStorage(clock=now)
        self.gate = GovernedGate(storage=lambda: self.storage, budget=FakeBudget, clock=now,
                                 table="v2", silence=lambda: FakeSilence(PLAN),
                                 seal_key=SealKey())
        bus = InMemoryCommandBus(TableGate(FakeBudget()))
        self.undo = GovernedUndo(storage=lambda: self.storage, bus=lambda: bus, clock=now)
        self.gov = GovernanceService(storage=lambda: self.storage, undo=self.undo)

    async def confirm(self) -> str:
        """一件 ``wait_until = T+24h`` 的 confirm（管家拟的对外消息）。"""
        decision = await self.gate.decide(GateRequest(
            scope=BUTLER, effect=EffectClass.OUTWARD, action="test.act", target="c:zhou",
            input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED, summary="测试动作",
            change="create", facts=FACTS, on_silence="do", deferral_ref="dfr_1"))
        assert decision.verdict == "confirm"
        return decision.decision_id

    async def unknown(self) -> str:
        """一件放行后记了「结果不明」的。"""
        decision = await self.gate.decide(req(EffectClass.OWNER_DOMAIN, key="k1"))
        await self.gate.record(OWNER, decision.decision_id, outcome="unknown", receipt_ref=None)
        return decision.decision_id

    async def pending(self, *, v2: bool | None) -> list[dict[str, Any]]:
        """经查询 ``governance.pending_decisions`` 取「等我」列表；``v2=None`` 不传这个参数。"""
        kwargs: dict[str, Any] = {} if v2 is None else {"v2": v2}
        specs = query_specs(gov=lambda: self.gov, undo=lambda: self.undo, **kwargs)
        spec = next(s for s in specs if s.name == "governance.pending_decisions")
        result = await spec.handler(OWNER, NoParams())
        rows: list[dict[str, Any]] = result["decisions"]  # type: ignore[assignment]
        return rows


@pytest.mark.parametrize("v2", [False, None])
async def test_pending_v1_shape(v2: bool | None) -> None:
    """``v2=False``（及不传）：每项键集合恰好是第一版的四个。"""
    rig = Rig()
    await rig.confirm()
    await rig.unknown()
    rows = await rig.pending(v2=v2)
    assert len(rows) == 2
    assert all(set(row) == V1_KEYS for row in rows)


async def test_pending_v2_shape() -> None:
    """``v2=True``：两项都九个键；结果不明的那件五个新键全空，等确认的带到点与命令名。"""
    rig = Rig()
    confirm_id = await rig.confirm()
    unknown_id = await rig.unknown()
    rows = {row["decision_id"]: row for row in await rig.pending(v2=True)}
    assert all(set(row) == V2_KEYS for row in rows.values())
    confirm, unknown = rows[confirm_id], rows[unknown_id]
    assert [unknown[k] for k in V2_KEYS - V1_KEYS] == [None] * 5
    assert confirm["wait_until"] == stamp(T + timedelta(hours=24))
    assert (confirm["on_silence"], confirm["basis"], confirm["draft_ref"],
            confirm["action"]) == ("do", None, None, "test.act")


async def test_records_basis() -> None:
    """久不回结论之后，``records`` 里那一行的 ``basis`` 是 ``silence_rule``。"""
    rig = Rig()
    decision_id = await rig.confirm()
    await rig.clock.advance(timedelta(hours=24).total_seconds())
    await rig.gate.settle(BUTLER, decision_id, act=True, reason="你一天没回，按说好的发了")
    rows = await rig.gov.records(OWNER)
    settled = [r for r in rows if r.decision_id == decision_id and r.basis is not None]
    assert [r.basis for r in settled] == ["silence_rule"]


async def test_overview_due_at_uses_wait_until() -> None:
    """概览「等我」：有 ``wait_until`` 的取它，没有的仍取 ``created_at``。"""
    storage = MemoryStorage(clock=lambda: T)
    governance = FakeGovernance(storage)
    await governance.add_decision(OWNER, PendingDecision(
        decision_id="dec_w", summary="等到点", created_at=T, commission_id=None,
        wait_until=T + timedelta(hours=24), on_silence="do", action="test.act"))
    await governance.add_decision(OWNER, PendingDecision(
        decision_id="dec_n", summary="一直等", created_at=T, commission_id=None))
    scheduler = FakeScheduler(FakeClock(T), storage)
    service = OverviewService(
        agenda=lambda: FakeAgenda(storage, profiles=FakeOwnerProfiles(), clock=lambda: T),
        governance=lambda: governance,
        commissions=lambda: CommissionService(storage, scheduler, now=lambda: T),
        notifications=None)
    waiting = {i["ref"]: i for i in (await service.overview(OWNER))["waiting"]}
    assert waiting["dec_w"]["due_at"] == (T + timedelta(hours=24)).isoformat()
    assert waiting["dec_n"]["due_at"] == T.isoformat()


def _composer() -> Composer:
    """第一版开、第二版显式关着的真治理接线（测试认证开着）。"""
    cfg = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s="},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": False}})
    composer = Composer(cfg.v1, server=cfg)
    import_event_modules()
    gate.compose(composer)
    composition_filler.compose(composer)
    composer.finish()
    return composer


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """第二版关着的应用。"""
    composer = _composer()
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


async def test_http_decisions_v1_shape(client: httpx.AsyncClient) -> None:
    """第二版关着：``GET /v2/decisions`` 每项恰好四个键。"""
    composer: Composer = client.composer  # type: ignore[attr-defined]
    g = composer.port(Gate)
    d = await g.decide(req(EffectClass.OWNER_DOMAIN, key="k1"))
    await g.record(OWNER, d.decision_id, outcome="unknown", receipt_ref=None)
    pending = (await client.get("/v2/decisions", headers={"X-Test-Owner": "own_a"})).json()
    assert [set(row) for row in pending["decisions"]] == [V1_KEYS]
