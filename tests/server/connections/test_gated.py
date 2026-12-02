"""过闸包装 ``GateCall`` 与各 ``Gated*``：每次出网都是 判定、调插件、留痕。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import anyio
import pytest

from plugins.connections._common.errors import SourceUnavailable, UncertainWriteFailed
from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.gated import (
    GateCall,
    GatedCalendar,
    GatedContacts,
    GateDenied,
    GatedMail,
    GatedSelfMessenger,
    GatedTodos,
)
from server.contexts.connections.application.guard import ConnectionGuard
from server.contexts.connections.domain.models import Connection
from server.contexts.connections.domain.rules import capabilities_for
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.connectors.sources import (
    EventDraft,
    EventPatch,
    ReauthRequired,
    SourceNotConnected,
    TodoDraft,
)
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar, FakeContacts, FakeMail, FakeSelfMessenger, FakeTodos

if TYPE_CHECKING:
    from server.contexts.connections.domain.models import CapabilityKind, ConnectionStatus
    from server.kernel.gate.ports import Gate
    from server.kernel.scope import Scope
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.connections.conftest import World

DOCS = ConnectionDocuments()
T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
OWNER = scope_for("own_a")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
ALL: frozenset[CapabilityKind] = frozenset(
    {"calendar", "todo", "contact", "mail", "doc", "message", "self_message"})


async def seed(storage: MemoryStorage, scope: Scope, *, provider: Any = "feishu",
               enabled: frozenset[CapabilityKind] = ALL, status: ConnectionStatus = "active",
               last_ok_at: datetime | None = None) -> Connection:
    """直接写一个连接文档。"""
    conn = Connection(
        id="con_01TEST", provider=provider, account="me@x.com", owner_external_ids=("me@x.com",),
        status=status, capabilities=capabilities_for(provider, ALL, enabled), granted_scopes=(),
        secret_refs=(), connected_at=T0, last_ok_at=last_ok_at)
    async with storage.unit_of_work(scope) as uow:
        await DOCS.put_connection(uow.documents, scope, conn, expected_version=None)
    return conn


@dataclass
class Rig:
    """一套过闸的假来源。"""

    gate: TableGate
    call: GateCall
    guard: ConnectionGuard
    cal: FakeCalendar
    todos: FakeTodos
    gcal: GatedCalendar
    gtodos: GatedTodos


def make_rig(world: World, gate: Any = None) -> Rig:
    """用 ``World`` 的存储、令牌服务与时钟装一套。"""
    gate = gate or TableGate(FakeBudget())
    guard = ConnectionGuard(storage=lambda: world.storage, tokens=world.tokens,
                            clock=world.clock)
    call = GateCall(gate=lambda: gate, guard=guard)
    cal, todos = FakeCalendar(source_id="feishu.calendar"), FakeTodos(source_id="feishu.todo")
    return Rig(gate, call, guard, cal, todos,
               GatedCalendar(cal, provider="feishu", call=call),
               GatedTodos(todos, provider="feishu", call=call))


def draft(title: str = "站会", label: Any = None) -> EventDraft:
    """一个只有主人自己的日程草稿。"""
    return EventDraft(title=title, start=T0, end=T0 + timedelta(hours=1), label=label)


async def test_read_records_allow_and_done(world: World) -> None:
    """一次读：一条 READ_EXTERNAL 判定、结果 done。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=7))
    assert len(rig.gate.decisions) == 1
    rec = next(iter(rig.gate.decisions.values()))
    assert rec.request.effect == EffectClass.READ_EXTERNAL and rec.verdict == "allow"
    assert rec.outcome == "done" and rec.request.change == "none"
    assert rec.request.action == "connections.feishu.calendar.list_events"
    assert rec.request.summary == "读你的 飞书 日历（11 月 30 日到 12 月 7 日）"
    assert rec.request.target == "self"


async def test_timeout_recorded_unknown_no_retry(world: World) -> None:
    """插件抛带 uncertain 的错：记 unknown、inner 只调一次。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    rig.cal.fail_next(UncertainWriteFailed(True, "超时"))
    with pytest.raises(UncertainWriteFailed):
        await rig.gcal.create_event(OWNER, draft())
    rec = next(iter(rig.gate.decisions.values()))
    assert rec.outcome == "unknown"
    assert len(rig.gate.decisions) == 1  # 只判定了一次，没有重发
    assert [e.title for e in await rig.cal.list_events(OWNER, start=T0, end=T0 + timedelta(1))
            ] == []  # 故障那次没真写
    # 同一件事再来：R0 挡住
    with pytest.raises(GateDenied) as info:
        await rig.gcal.create_event(OWNER, draft())
    assert "不清楚" in str(info.value) and info.value.code == "gate_denied"


async def test_read_timeout_recorded_failed(world: World) -> None:
    """读超时（结果不明）也记 failed：读没有效应，不进「等我」；同样的读可以再来。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    rig.cal.fail_next(SourceUnavailable("超时", retryable=True, uncertain=True))
    with pytest.raises(SourceUnavailable):
        await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    assert next(iter(rig.gate.decisions.values())).outcome == "failed"
    await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    assert [r.verdict for r in rig.gate.decisions.values()] == ["allow", "allow"]


async def test_unlabelled_butler_read_is_external_derived(world: World) -> None:
    """管家没带标签的读：外部标签、EXTERNAL_DERIVED，R8 照放行；主人读是 OWNER_SAID。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    await rig.gcal.list_events(BUTLER, start=T0, end=T0 + timedelta(days=1))
    await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    butler, owner = rig.gate.decisions.values()
    assert butler.request.origin == Origin.EXTERNAL_DERIVED
    assert butler.request.input_labels == (EXTERNAL_LABEL,) and butler.verdict == "allow"
    assert owner.request.origin == Origin.OWNER_SAID
    assert owner.request.input_labels == (OWNER_LABEL,)


async def test_plain_failure_recorded_failed(world: World) -> None:
    """不带 uncertain 的失败记 failed。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    rig.cal.fail_next(RuntimeError("坏了"))
    with pytest.raises(RuntimeError):
        await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    assert next(iter(rig.gate.decisions.values())).outcome == "failed"


async def test_reauth_from_inner_marks_connection(world: World) -> None:
    """插件抛 ReauthRequired：连接标 needs_reauth、判定记 failed、错误原样抛。"""
    conn = await seed(world.storage, OWNER)
    rig = make_rig(world)
    rig.cal.fail_next(ReauthRequired(conn.id))
    with pytest.raises(ReauthRequired):
        await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    found = await DOCS.connection(world.storage.documents, OWNER, conn.id)
    assert found is not None and found[0].status == "needs_reauth"
    assert next(iter(rig.gate.decisions.values())).outcome == "failed"
    assert len(await world.events(OWNER, "connections.ConnectionNeedsReauth")) == 1
    # 之后不再出网：守卫直接要重新授权，也不再判定
    with pytest.raises(ReauthRequired):
        await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    assert len(rig.gate.decisions) == 1


async def test_disabled_capability_not_connected_no_gate(world: World) -> None:
    """没连、或这类没打开：SourceNotConnected，零次判定、零次调用。"""
    rig = make_rig(world)
    with pytest.raises(SourceNotConnected):
        await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    await seed(world.storage, OWNER, enabled=frozenset({"todo"}))
    with pytest.raises(SourceNotConnected) as info:
        await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    assert info.value.kind == "calendar"
    assert rig.gate.decisions == {}


async def test_butler_write_without_label_denied_on_modify(world: World) -> None:
    """管家改日程没带标签：按外部内容算，R1 拒绝，inner 零次调用。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    ev = await rig.gcal.create_event(OWNER, draft())
    with pytest.raises(GateDenied):
        await rig.gcal.update_event(BUTLER, ev.external_id, EventPatch(title="改名"))
    page = await rig.cal.list_events(OWNER, start=T0, end=T0 + timedelta(hours=1))
    assert [e.title for e in page] == ["站会"]  # 没被改
    rules = [r.rule for r in rig.gate.decisions.values()]
    assert rules == ["R3", "R1"]


async def test_butler_write_with_owner_label_allowed(world: World) -> None:
    """管家带了主人标签的补丁：BUTLER_DRAFTED，放行。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    ev = await rig.gcal.create_event(OWNER, draft())
    await rig.gcal.update_event(BUTLER, ev.external_id,
                                EventPatch(title="改名", label=OWNER_LABEL))
    last = list(rig.gate.decisions.values())[-1]
    assert last.request.origin == Origin.BUTLER_DRAFTED and last.verdict == "allow"


async def test_external_label_makes_external_derived(world: World) -> None:
    """草稿带外部标签：来源记 EXTERNAL_DERIVED，新建仍放行（标为待核实）。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    await rig.gcal.create_event(BUTLER, draft(label=EXTERNAL_LABEL))
    rec = next(iter(rig.gate.decisions.values()))
    assert rec.request.origin == Origin.EXTERNAL_DERIVED and rec.verdict == "allow"


async def test_owner_write_has_idempotency_key(world: World) -> None:
    """主人写：幂等键非空、来源 OWNER_SAID；读没有键。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    await rig.gcal.create_event(OWNER, draft())
    await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=1))
    write, read = rig.gate.decisions.values()
    assert write.request.origin == Origin.OWNER_SAID
    assert write.request.effect == EffectClass.OWNER_DOMAIN and write.request.change == "create"
    assert write.request.idempotency_key is not None
    assert write.request.idempotency_key.startswith("connections.feishu.calendar.create_event:")
    assert write.request.input_labels == (OWNER_LABEL,)
    assert read.request.idempotency_key is None
    assert write.receipt_ref is not None


async def test_summary_has_no_title(world: World) -> None:
    """日程标题、待办标题、联系人查询词都不进判定摘要。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    contacts = GatedContacts(FakeContacts(source_id="feishu.contact"), provider="feishu",
                             call=rig.call)
    mail = GatedMail(FakeMail(source_id="feishu.mail", clock=_Clock()), provider="feishu",
                     call=rig.call)
    await rig.gcal.create_event(OWNER, draft("机密：并购谈判"))
    await rig.gtodos.create_todo(OWNER, TodoDraft(title="机密：并购谈判"))
    await contacts.list_contacts(OWNER, query="机密：并购谈判")
    await mail.search(OWNER, "机密：并购谈判")
    assert len(rig.gate.decisions) == 4
    for rec in rig.gate.decisions.values():
        assert "机密" not in rec.request.summary and "并购" not in rec.request.summary
        assert 0 < len(rec.request.summary) <= 200


class _Clock:
    """FakeMail 要的时钟。"""

    now = T0


async def test_send_to_self_is_outward_self(world: World) -> None:
    """给自己发消息：OUTWARD、target self、change create；不含正文。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    msgr = FakeSelfMessenger(source_id="feishu.self_message")
    gated = GatedSelfMessenger(msgr, provider="feishu", call=rig.call)
    assert gated.source_id == "feishu.self_message"
    mid = await gated.send_to_self(OWNER, "机密：并购谈判")
    rec = next(iter(rig.gate.decisions.values()))
    assert rec.request.effect == EffectClass.OUTWARD and rec.request.target == "self"
    assert rec.request.change == "create" and rec.rule == "R4"
    assert "机密" not in rec.request.summary and rec.receipt_ref == mid


async def test_guard_succeeded_updates_last_ok_throttled(world: World) -> None:
    """last_ok_at 比现在早 60 秒以上才写。"""
    conn = await seed(world.storage, OWNER, last_ok_at=T0 - timedelta(seconds=10))
    rig = make_rig(world)
    await rig.guard.succeeded(OWNER, conn)
    found = await DOCS.connection(world.storage.documents, OWNER, conn.id)
    assert found is not None and found[0].last_ok_at == T0 - timedelta(seconds=10)
    world.clock.advance(120)
    await rig.guard.succeeded(OWNER, conn)
    found = await DOCS.connection(world.storage.documents, OWNER, conn.id)
    assert found is not None and found[0].last_ok_at == world.clock()


async def test_denied_reason_and_decision_id(world: World) -> None:
    """GateDenied 带理由与判定号。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    ev = await rig.gcal.create_event(OWNER, draft())
    with pytest.raises(GateDenied) as info:
        await rig.gcal.delete_event(BUTLER, ev.external_id)
    assert info.value.decision_id in rig.gate.decisions
    assert info.value.reason


async def test_real_gate_integration(world: World) -> None:
    """换成真闸门：一读一写，各有 GateDecided，读之后有 EffectRecorded。"""
    await seed(world.storage, OWNER)
    real: Gate = GovernedGate(storage=lambda: world.storage, budget=lambda: FakeBudget(),
                              clock=world.clock)
    rig = make_rig(world, real)
    await rig.gcal.list_events(OWNER, start=T0, end=T0 + timedelta(days=7))
    assert len(await world.events(OWNER, "governance.GateDecided")) == 1
    assert len(await world.events(OWNER, "governance.EffectRecorded")) == 1
    await rig.gcal.create_event(OWNER, draft())
    assert len(await world.events(OWNER, "governance.GateDecided")) == 2
    assert len(await world.events(OWNER, "governance.EffectRecorded")) == 2


async def test_cancel_during_read_recorded_failed(world: World) -> None:
    """读被取消：记 failed（不是 unknown）。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)

    async def slow() -> None:
        await anyio.sleep(10)

    with anyio.move_on_after(0.05):
        await rig.call.run(
            OWNER, provider="feishu", kind="calendar", op="list_events",
            effect=EffectClass.READ_EXTERNAL, summary="测试", change="none", labels=None,
            key_payload=None, call=slow)
    assert next(iter(rig.gate.decisions.values())).outcome == "failed"


async def test_cancel_during_call_recorded_unknown(world: World) -> None:
    """调用中被取消：屏蔽取消记 unknown，取消照常传出去。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)

    async def slow() -> None:
        await anyio.sleep(10)

    with anyio.move_on_after(0.05) as scope_:
        await rig.call.run(
            OWNER, provider="feishu", kind="calendar", op="create_event",
            effect=EffectClass.OWNER_DOMAIN, summary="测试", change="create", labels=None,
            key_payload={"n": 1}, call=slow)
    assert scope_.cancelled_caught
    assert next(iter(rig.gate.decisions.values())).outcome == "unknown"


async def test_get_event_is_read_external(world: World) -> None:
    """get_event：一条 READ_EXTERNAL 判定，没有幂等键，摘要不含外部 id。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    created = await rig.gcal.create_event(OWNER, draft())
    got = await rig.gcal.get_event(OWNER, created.external_id)
    assert got is not None and await rig.gcal.get_event(OWNER, "nope") is None
    reads = [r for r in rig.gate.decisions.values()
             if r.request.action.endswith(".get_event")]
    assert len(reads) == 2
    for rec in reads:
        assert rec.request.effect == EffectClass.READ_EXTERNAL and rec.request.change == "none"
        assert rec.request.idempotency_key is None and rec.outcome == "done"
        assert created.external_id not in rec.request.summary


async def test_create_with_client_id_has_no_gate_key_when_source_dedupes(world: World) -> None:
    """带 client_id 且来源去重：不给闸门幂等键；不带仍给；不去重的来源（Google Tasks）照给。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    await rig.gcal.create_event(OWNER, EventDraft("甲", T0, T0 + timedelta(hours=1),
                                                  client_id="c1", notes="机密备注"))
    await rig.gcal.create_event(OWNER, draft("乙"))
    await rig.gtodos.create_todo(OWNER, TodoDraft("丙", client_id="c2"))
    rig.todos.dedupes_client_id = False
    await rig.gtodos.create_todo(OWNER, TodoDraft("丁", client_id="c3"))
    keys = [r.request.idempotency_key for r in rig.gate.decisions.values()]
    assert keys[0] is None and keys[1] is not None
    assert keys[2] is None and keys[3] is not None
    for rec in rig.gate.decisions.values():
        assert "机密" not in rec.request.summary


async def test_retry_with_client_id_not_blocked_by_unclear_result(world: World) -> None:
    """带 client_id 的建日程结果不明后再来一次：不被 R0 挡（重发由对方去重）。"""
    await seed(world.storage, OWNER)
    rig = make_rig(world)
    rig.cal.fail_next(UncertainWriteFailed(True, "超时"))
    d = EventDraft("甲", T0, T0 + timedelta(hours=1), client_id="c1")
    with pytest.raises(UncertainWriteFailed):
        await rig.gcal.create_event(OWNER, d)
    again = await rig.gcal.create_event(OWNER, d)
    assert again.external_id
