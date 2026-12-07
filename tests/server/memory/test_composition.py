"""记忆的组合模块：接得上、交出真 ``MemoryApi``、命令都在人与关系一栏、上限取配置、
「忘掉」后撤回句柄经事件处理器丢弃；``context.yaml`` 与代码里的登记一致。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
import yaml

import server.kernel.events.registry as event_registry
from server.composition import Composer, compose_all
from server.contexts.memory.adapters.documents import (
    ASSERTIONS,
    BATCHES,
    ENTITIES,
    NOTES,
    QUOTA,
    REVISIONS,
)
from server.contexts.memory.adapters.export import MemoryExportable
from server.contexts.memory.adapters.vector_export import VectorExportable
from server.contexts.memory.api import MemoryApi
from server.contexts.memory.application.handlers import DiscardForgotten
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.domain.errors import MemoryLimitReached
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.events.envelope import EventEnvelope
from server.kernel.events.ports import EventHandlerRegistry
from server.kernel.gate.ports import UndoRegistry
from server.kernel.scope import Actor, Label
from tests.fakes.scope import FakeScopeIssuer
from tests.server.test_v1_wiring import config

from ._env import T0, A, Env

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult
    from server.kernel.events.memory import InMemoryEventBus
    from tests.fakes.gate import FakeUndo

MODULES = ["server.composition.memory", "tests.fakes.composition_filler"]
CONTEXT_YAML = Path(__file__).resolve().parents[3] / "server/contexts/memory/context.yaml"


def _bindings(composer: Composer) -> list[tuple[str, str]]:
    """登记的（事件类型，处理器名）。"""
    return [(b.type, b.name) for b in composer._events]


def test_memory_module_composes_and_provides_real_service() -> None:
    """收尾成功；MemoryApi 是真实现；本线命令都在 people 栏；迁移集合、导出、订阅都在。"""
    composer = compose_all(config(), modules=MODULES)
    assert isinstance(composer.port(MemoryApi), MemoryService)
    bus = cast("CommandBus", composer.port(CommandBus))
    forms = [f for f in bus.forms("zh") if f.command.startswith("memory.")]
    assert {f.command for f in forms} == {n for n in composer.commands()
                                          if n.startswith("memory.")}
    assert len(forms) == 19 and all(f.section == "people" for f in forms)
    assert "memory" in composer.migration_sets()
    assert [type(e) for e in composer.exportables()] == [MemoryExportable, VectorExportable]
    assert ("memory.AssertionForgotten", "memory.discard_undo") in _bindings(composer)


def _limited_config(**memory: Any) -> ServerConfig:
    """与 ``config()`` 相同，只是 ``v1.memory`` 段换成给的值。"""
    raw = config().model_dump(mode="json")
    raw["v1"]["memory"] = memory
    return ServerConfig.model_validate(raw)


async def test_limits_come_from_config_section() -> None:
    """max_entities 取自 v1.memory：到上限再建明确报错。"""
    composer = compose_all(_limited_config(max_entities=1), modules=MODULES)
    bus = cast("CommandBus", composer.port(CommandBus))
    await bus.dispatch(A, "memory.create_entity", {"kind": "person", "name": "张三"})
    with pytest.raises(MemoryLimitReached):
        await bus.dispatch(A, "memory.create_entity", {"kind": "person", "name": "李四"})


async def _ok(bus: CommandBus, name: str, payload: dict[str, Any]) -> CommandResult:
    """派发一条主人命令并断言办成了。"""
    result = await bus.dispatch(A, name, payload)
    assert result.ok, result.reason
    return result


async def test_forget_discards_undo_handles_via_event() -> None:
    """记一条、改一次，再忘掉：事件处理器把两次的撤回句柄都丢掉了。"""
    composer = compose_all(config(), modules=MODULES)
    bus = cast("CommandBus", composer.port(CommandBus))
    undo = cast("FakeUndo", composer.port(UndoRegistry))
    events = cast("InMemoryEventBus", composer.port(EventHandlerRegistry))
    person = await _ok(bus, "memory.create_entity", {"kind": "person", "name": "王小明"})
    asr = await _ok(bus, "memory.record", {"subject": person.data["id"],
                                           "predicate": "note.passport", "value": "E12345678"})
    fixed = await _ok(bus, "memory.correct", {"assertion_id": asr.data["id"],
                                              "new_value": "E87654321"})
    handles = {r.undo.undo_id for r in (asr, fixed) if r.undo is not None}
    assert len(handles) == 2 and handles <= set(undo.entries)
    await _ok(bus, "memory.forget", {"assertion_id": asr.data["id"]})
    await events.idle()
    assert not handles & set(undo.entries)
    assert person.undo is not None and person.undo.undo_id in undo.entries


async def test_discard_forgotten_is_idempotent() -> None:
    """事件里的每个句柄都丢弃；已经没有的也算处理过，再投一次不出错。"""
    env = Env()
    person = await env.ok("memory.create_entity", {"kind": "person", "name": "张三"})
    asr = await env.ok("memory.record", {"subject": person.data["id"], "predicate": "title",
                                         "value": "总监"})
    assert asr.undo is not None
    handler = DiscardForgotten(undo=lambda: env.undo, issuer=lambda: FakeScopeIssuer())
    envelope = EventEnvelope(
        event_id="evt_1", owner_id=A.owner_id, seq=1, type="memory.AssertionForgotten",
        actor=Actor("owner", "own_a"), label=Label(A.compartment, "owner"), at=T0,
        commission_id=None, causation_id=None,
        payload={"kind": "assertion", "target_id": asr.data["id"],
                 "undo_ids": [asr.undo.undo_id, "undo_gone"]})
    await handler(envelope)
    assert asr.undo.undo_id not in env.undo.entries
    await handler(envelope)


def test_context_yaml_matches_registration() -> None:
    """context.yaml 的命令、查询、事件、订阅、集合、迁移集合与代码里登记的一致。"""
    declared = yaml.safe_load(CONTEXT_YAML.read_text(encoding="utf-8"))
    composer = compose_all(config(), modules=MODULES)
    assert declared["name"] == "memory"
    assert set(declared["commands"]) == {n for n in composer.commands()
                                         if n.startswith("memory.")}
    assert set(declared["queries"]) == {n for n in composer.queries()
                                        if n.startswith("memory.")}
    assert set(declared["events"]) == {n for n in event_registry._REGISTRY
                                       if n.startswith("memory.")}
    assert set(declared["subscribes"]) == {t for t, name in _bindings(composer)
                                           if name.startswith("memory.")}
    assert set(declared["collections"]) == {ENTITIES, ASSERTIONS, REVISIONS, BATCHES,
                                            NOTES, QUOTA}
    assert declared["exportables"] == [e.name for e in composer.exportables()]
    assert declared["migration_set"] == "memory"
