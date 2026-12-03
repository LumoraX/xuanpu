"""治理的命令与查询：登记进命令总线、表单齐备，主人经总线撤回、拍板、翻留痕。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel

from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.application.governance_service import GovernanceService
from server.contexts.governance.application.undo_service import GovernedUndo
from server.contexts.governance.forms import command_specs, query_specs
from server.kernel.commands import CommandResult, CommandSpec, InMemoryCommandBus
from server.kernel.errors import PermissionDeniedError
from server.kernel.forms import form_from_model
from server.kernel.gate.policy import PolicyContext, Verdict
from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.scope import OWNER_LABEL, Actor, Label
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.models import FakeBudget
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.commands import CommandContext
    from server.kernel.scope import Scope

A = scope_for("own_a")


class Empty(BaseModel):
    """反向命令不要入参。"""


def _confirm(request: GateRequest, ctx: PolicyContext) -> Verdict:
    """测试用策略：对外发信要主人定，其余放行。"""
    if request.action == "mail.send":
        return Verdict("R9", "confirm", "要主人定")
    return Verdict("R9", "allow", "放行")


class Env:
    """一套真治理服务，接在同一份内存存储与命令总线上。"""

    def __init__(self) -> None:
        """造齐服务并登记两条命令、三条查询与一条反向命令。"""
        self.clock = FakeClock(datetime(2026, 12, 1, 9, tzinfo=UTC))
        now = lambda: self.clock.now  # noqa: E731
        self.storage = MemoryStorage(clock=now)
        self.gate = GovernedGate(storage=lambda: self.storage, budget=lambda: FakeBudget(),
                                 clock=now, policy=_confirm)
        self.bus = InMemoryCommandBus(self.gate)
        self.undo = GovernedUndo(storage=lambda: self.storage, bus=lambda: self.bus, clock=now)
        self.gov = GovernanceService(storage=lambda: self.storage, undo=self.undo)
        self.restored = 0
        self.bus.register(CommandSpec(
            name="notes.restore", input_model=Empty, handler=self._restore,
            form=form_from_model(Empty, section="files"), effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "还原", "en": "Restore"}, undoable=False))
        for spec in command_specs(gate=lambda: self.gate, undo=lambda: self.undo):
            self.bus.register(spec)
        for query in query_specs(gov=lambda: self.gov, undo=lambda: self.undo):
            self.bus.register_query(query)

    async def _restore(self, scope: Scope, payload: BaseModel,
                       ctx: CommandContext) -> CommandResult:
        """反向命令：计数。"""
        self.restored += 1
        return CommandResult(ok=True, data={})


async def test_commands_registered_with_forms() -> None:
    """验收 13：两条命令都带表单：栏目 records、有效应。"""
    env = Env()
    forms = {f.command: f for f in env.bus.forms("zh")}
    assert {f.command for f in env.bus.forms("en")} == set(forms)
    for spec in command_specs(gate=lambda: env.gate, undo=lambda: env.undo):
        assert forms[spec.name].section == "records"
        assert spec.effect is EffectClass.OWNER_DOMAIN
        assert spec.change == "modify"
        assert spec.undoable is False
    assert forms["governance.undo"].list_query == "governance.undoables"
    assert forms["governance.resolve_decision"].list_query == "governance.pending_decisions"


async def test_owner_undoes_via_bus() -> None:
    """主人经总线撤回成功，反向命令执行了一次；undoables 查询随之清空。"""
    env = Env()
    handle = await env.undo.register(A, command="notes.restore", inverse={}, summary="改了")
    listed = await env.bus.query(A, "governance.undoables", {})
    assert [u["undo_id"] for u in listed["undoables"]] == [handle.undo_id]
    assert set(listed["undoables"][0]) == {"undo_id", "summary", "created_at", "expires_at"}
    result = await env.bus.dispatch(A, "governance.undo", {"undo_id": handle.undo_id})
    assert result.ok
    assert env.restored == 1
    assert (await env.bus.query(A, "governance.undoables", {}))["undoables"] == []


async def test_owner_resolves_pending_via_bus() -> None:
    """主人经总线对等定的事拍板；之后不再在待定列表里。"""
    env = Env()
    request = GateRequest(
        scope=A, effect=EffectClass.OUTWARD, action="mail.send", target="x@y.z",
        input_labels=(Label(A.compartment, "owner"),), origin=Origin.OWNER_SAID,
        summary="发一封信")
    decision = await env.gate.decide(request)
    await env.gate.request_confirmation(A, decision.decision_id)
    pending = await env.bus.query(A, "governance.pending_decisions", {})
    assert [d["decision_id"] for d in pending["decisions"]] == [decision.decision_id]
    assert pending["decisions"][0]["commission_id"] is None
    result = await env.bus.dispatch(A, "governance.resolve_decision", {
        "decision_id": decision.decision_id, "approved": True})
    assert result.ok
    assert result.data == {"decision_id": decision.decision_id, "resolution": "approved"}
    assert (await env.bus.query(A, "governance.pending_decisions", {}))["decisions"] == []


async def test_records_query_pages() -> None:
    """留痕查询：limit 2 给两条与 next_after；翻到头 next_after 为 None。"""
    env = Env()
    for i in range(3):
        await env.gate.decide(GateRequest(
            scope=A, effect=EffectClass.OWNER_DOMAIN, action=f"notes.edit{i}", target="self",
            input_labels=(Label(A.compartment, "owner"),), origin=Origin.OWNER_SAID,
            summary=f"改{i}"))
        await env.clock.advance(1)
    page = await env.bus.query(A, "governance.records", {"limit": "2"})
    assert len(page["records"]) == 2
    assert page["next_after"] == page["records"][-1]["id"]
    first = page["records"][0]
    assert set(first) >= {"id", "at", "actor", "action", "summary", "undo_id"}
    assert first["actor"] == {"kind": "owner", "id": "own_a"}
    assert isinstance(first["at"], str)
    rest = await env.bus.query(A, "governance.records", {"after": page["next_after"],
                                                         "limit": "2"})
    assert len(rest["records"]) == 1
    assert rest["next_after"] is None


async def test_records_query_shows_verdict() -> None:
    """留痕带过闸时的判定：看得出哪次放行、哪次要主人定或被拒（I1：外来内容引出的改动被拒，
    主人在留痕里要看得到这次拒绝）。"""
    env = Env()
    for action in ("mail.send", "notes.edit"):
        await env.gate.decide(GateRequest(
            scope=A, effect=EffectClass.OWNER_DOMAIN, action=action, target="self",
            input_labels=(Label(A.compartment, "owner"),), origin=Origin.OWNER_SAID,
            summary=action))
    rows = (await env.bus.query(A, "governance.records", {}))["records"]
    assert {r["action"]: r["verdict"] for r in rows} == {
        "mail.send": "confirm", "notes.edit": "allow"}


async def test_butler_cannot_resolve_via_bus() -> None:
    """管家起草的拍板被拒：判定仍在等主人定。"""
    env = Env()
    decision = await env.gate.decide(GateRequest(
        scope=A, effect=EffectClass.OUTWARD, action="mail.send", target="x@y.z",
        input_labels=(Label(A.compartment, "owner"),), origin=Origin.OWNER_SAID,
        summary="发一封信"))
    await env.gate.request_confirmation(A, decision.decision_id)
    butler = scope_for("own_a", Actor("butler", "butler"))
    try:
        result = await env.bus.dispatch(
            butler, "governance.resolve_decision",
            {"decision_id": decision.decision_id, "approved": True},
            origin=Origin.BUTLER_DRAFTED, labels=(OWNER_LABEL,))
        assert not result.ok
    except PermissionDeniedError:
        pass
    pending = await env.bus.query(A, "governance.pending_decisions", {})
    assert [d["decision_id"] for d in pending["decisions"]] == [decision.decision_id]
