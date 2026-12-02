"""手动兜底（验收 12）：每个命令都有表单、都是 OWNER_DOMAIN；表单与管家同一份入参得到同样的文档与留痕；
每条成功的改动都交回 30 天的撤回句柄（验收 7）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.application.store import AgendaStore
from server.contexts.agenda.application.wiring import command_specs
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
BUTLER = A.as_actor(Actor("butler", "butler"))
SECTIONS = {"matters", "todos", "calendar", "reminders"}


async def test_every_command_has_owner_domain_form(h: Harness) -> None:
    """每条命令都登记了表单（在四栏之一）、都声明 OWNER_DOMAIN；列表查询都登记了。"""
    h.install()
    specs = command_specs(h.ports)
    forms = {f.command: f for f in h.bus.forms("zh")}
    assert set(forms) == {s.name for s in specs}
    for spec in specs:
        assert spec.effect is EffectClass.OWNER_DOMAIN, spec.name
        assert forms[spec.name].section in SECTIONS, spec.name
        if spec.form.list_query is not None:
            await h.bus.query(A, spec.form.list_query, {})
    assert {s.name for s in specs} >= {
        "agenda.create_todo", "agenda.update_todo", "agenda.complete_todo", "agenda.reopen_todo",
        "agenda.delete_todo", "agenda.create_event", "agenda.update_event",
        "agenda.delete_event", "agenda.draft_invitation", "agenda.discard_invitation",
        "agenda.retry_sync", "agenda.set_reminder", "agenda.update_reminder",
        "agenda.cancel_reminder", "agenda.create_matter", "agenda.update_matter",
        "agenda.archive_matter", "agenda.record_commitment", "agenda.update_commitment",
        "agenda.close_commitment", "agenda.restore_item"}


async def test_form_and_butler_same_result(h: Harness) -> None:
    """同一份入参：主人经表单、管家带主人标签经命令总线，文档与标签一样，留痕都是 R3 放行、办成。"""
    h.install()
    payload = {"title": "订机票", "due": h.now() + timedelta(days=2), "matter_id": "mt_1"}
    by_form = await h.bus.dispatch(A, "agenda.create_todo", payload)
    by_butler = await h.bus.dispatch(BUTLER, "agenda.create_todo", payload,
                                     labels=[OWNER_LABEL], origin=Origin.BUTLER_DRAFTED)
    store = AgendaStore(h.storage)
    one = await store.get(A, "todo", by_form.data["id"])
    two = await store.get(A, "todo", by_butler.data["id"])
    assert one is not None and two is not None
    assert (one.body, one.label) == (two.body, two.label)
    records = [r for r in h.gate.decisions.values() if r.request.action == "agenda.create_todo"]
    assert [(r.rule, r.verdict, r.outcome) for r in records] == [("R3", "allow", "done")] * 2


async def _run(h: Harness, name: str, payload: dict[str, Any]) -> CommandResult:
    """派发并断言办成、带 30 天的撤回句柄。"""
    result = await h.bus.dispatch(A, name, payload)
    assert result.ok, (name, result.reason)
    assert result.undo is not None and result.undo.expires_at == h.now() + timedelta(days=30), \
        name
    return result


async def test_every_mutation_returns_undo(h: Harness) -> None:
    """每条新建、修改、删除命令的成功路径都交回撤回句柄。"""
    h.install()
    later = h.now() + timedelta(days=1)
    todo = (await _run(h, "agenda.create_todo", {"title": "t"})).data["id"]
    await _run(h, "agenda.update_todo", {"todo_id": todo, "title": "t2"})
    await _run(h, "agenda.complete_todo", {"todo_id": todo})
    await _run(h, "agenda.reopen_todo", {"todo_id": todo})
    await _run(h, "agenda.delete_todo", {"todo_id": todo})
    event = (await _run(h, "agenda.create_event", {"title": "e", "start": later,
                                                   "end": later + timedelta(hours=1)}))
    await _run(h, "agenda.update_event", {"event_id": event.data["id"], "title": "e2"})
    await _run(h, "agenda.delete_event", {"event_id": event.data["id"]})
    invitation = await _run(h, "agenda.draft_invitation", {
        "title": "i", "attendees": "老张", "start": later, "end": later + timedelta(hours=1)})
    await _run(h, "agenda.discard_invitation", {"invitation_id": invitation.data["id"]})
    reminder = (await _run(h, "agenda.set_reminder", {"at": later, "text": "r"})).data["id"]
    await _run(h, "agenda.update_reminder", {"reminder_id": reminder, "text": "r2"})
    await _run(h, "agenda.cancel_reminder", {"reminder_id": reminder})
    matter = (await _run(h, "agenda.create_matter", {"title": "m"})).data["id"]
    await _run(h, "agenda.update_matter", {"matter_id": matter, "description": "d"})
    await _run(h, "agenda.archive_matter", {"matter_id": matter})
    promise = (await _run(h, "agenda.record_commitment", {"title": "c",
                                                          "due_at": later})).data["id"]
    await _run(h, "agenda.update_commitment", {"commitment_id": promise, "counterparty": "王"})
    await _run(h, "agenda.close_commitment", {"commitment_id": promise, "outcome": "kept"})
    await _run(h, "agenda.delete_commitment", {"commitment_id": promise})
