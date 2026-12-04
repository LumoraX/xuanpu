"""一轮管家对着 L4 的真事务命令：办成的只回 id；办不成的只说没办成，处理函数的原话不进规划。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from server.contexts.agenda.application.ports import AgendaPorts
from server.contexts.agenda.application.wiring import install
from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.application.acting import ButlerActions, ToolCatalog
from server.contexts.steward.application.filing import Filing
from server.contexts.steward.application.planner import REPLY
from server.contexts.steward.application.turn import TurnRunner
from server.contexts.steward.inquiry.application.search import PolicySource
from server.kernel.config_sections.agenda import AgendaSection
from server.kernel.config_sections.steward import StewardSection
from server.kernel.connectors.sources import SourceDirectory
from server.kernel.gate.ports import UndoRegistry
from server.kernel.scope import ScopeIssuer
from tests.fakes.workshop import FakeWorkshop
from tests.server.steward.harness import make_world, model_reply, tool_call
from tests.server.steward.test_turn_filing import (
    A,
    AskedAll,
    NoAttention,
    NoFollowUps,
    Rig,
    say,
    understand,
)

if TYPE_CHECKING:
    from server.kernel.storage.memory import MemoryStorage

MISSING = "todo_x9"


def _rig() -> Rig:
    """造世界，把 L4 的真事务命令与查询登记到总线上，接好一轮管家。"""
    w = make_world()
    now = lambda: w.clock.now  # noqa: E731
    ports = AgendaPorts(
        storage=w.storage, bus=w.bus, undo=w.ports[UndoRegistry],  # type: ignore[arg-type]
        scheduler=w.scheduler, notifier=w.notifier,
        sources=w.ports[SourceDirectory],  # type: ignore[arg-type]
        profiles=w.profiles, issuer=w.ports[ScopeIssuer],  # type: ignore[arg-type]
        clock=now, settings=AgendaSection())
    agenda = install(w.bus, None, lambda: ports)
    docs = StewardDocuments(lambda: w.storage, clock=now)
    section = StewardSection()
    catalog = ToolCatalog(lambda: w.bus._commands, allow=section.butler_commands)
    actions = ButlerActions(lambda: w.bus, catalog)
    filing = Filing(actions=actions, bus=lambda: w.bus, vault=lambda: w.vault,
                    memory=lambda: w.memory, storage=lambda: w.storage, docs=docs)
    storage: MemoryStorage = w.storage  # type: ignore[assignment]
    workshop = FakeWorkshop(storage)
    runner = TurnRunner(
        docs=docs, souls=AskedAll(docs, clock=now), filing=filing, actions=actions,
        catalog=catalog, model=lambda: w.model, commission=lambda: w.commission,
        workshop=lambda: workshop, agenda=lambda: agenda, memory=lambda: w.memory,
        web_search=lambda: None,
        policies=PolicySource(memory=lambda: w.memory, profiles=lambda: w.profiles),
        attention=NoAttention(), followups=NoFollowUps(),
        profiles=lambda: w.profiles, section=section, clock=now)
    return Rig(w, docs, runner, workshop)


def _tool_results(r: Rig) -> list[str]:
    """最后一次规划调用里看得到的全部工具结果。"""
    last = r.w.model.calls[-1].request.messages
    return [str(m["content"]) for m in last if m["role"] == "tool"]


async def test_real_agenda_create_ok_and_update_missing() -> None:
    """建待办办成，回 id；改一条不存在的待办，结果只说没办成，处理函数的原话（含 id）不进规划。"""
    r = _rig()
    msg = await say(r, "记个待办：买牛奶")
    r.w.model.script = [
        model_reply(understand(literal="记个待办：买牛奶", goal="记待办")),
        model_reply(tool_call("agenda__create_todo", title="买牛奶")),
        model_reply(tool_call("agenda__update_todo", todo_id=MISSING, title="买牛奶")),
        model_reply(tool_call("agenda__update_todo", todo_id="")),
        model_reply(tool_call(REPLY, text="记下了。", claims=[])),
    ]
    await r.runner.run(A, msg)

    todos = await r.w.storage.documents.query(A, "agenda.todo", limit=10)
    assert [d.body["title"] for d in todos.items] == ["买牛奶"]
    created, missing, invalid = _tool_results(r)[-3:]
    assert created.startswith("agenda.create_todo 办成了") and "id " in created
    assert missing.startswith("agenda.update_todo 没办成")
    assert MISSING not in missing and "不存在" not in missing
    assert invalid.startswith("agenda__update_todo 的参数不合模式")
    dumped = json.dumps([str(m) for m in r.w.model.calls[-1].request.messages],
                        ensure_ascii=False)
    assert "不存在" not in dumped
