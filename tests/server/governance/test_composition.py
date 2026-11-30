"""治理线的组合模块：接得上、交出三个端口、登记命令与迁移集合。"""

from __future__ import annotations

from typing import cast

from pydantic import BaseModel, ConfigDict

from server.composition import compose_all, import_event_modules
from server.contexts.governance.api import GovernanceApi
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.commands import CommandBus
from server.kernel.events.registry import UnknownEventType, event_type, registered
from server.kernel.gate.ports import Gate, UndoRegistry
from tests.server.test_v1_wiring import config


def _ensure_memory_event() -> None:
    """记忆线的 events.py 还没并进来时，登记一个替身，好让这条线单独组合。"""
    import_event_modules()
    try:
        registered("memory.AssertionForgotten")
    except UnknownEventType:
        @event_type("memory.AssertionForgotten")
        class _Stand(BaseModel):
            """替身：只在记忆线还没并入时存在。"""

            model_config = ConfigDict(extra="forbid")

            kind: str


MODULES = ["server.composition.gate", "tests.fakes.composition_filler"]


def test_gate_module_composes_and_provides() -> None:
    """收尾成功；Gate 是真闸门，撤回与治理端口都交出了，总线里有治理命令。"""
    _ensure_memory_event()
    composer = compose_all(config(), modules=MODULES)
    assert isinstance(composer.port(Gate), GovernedGate)
    assert UndoRegistry in composer.ports()
    assert GovernanceApi in composer.ports()
    bus = cast("CommandBus", composer.port(CommandBus))
    names = {f.command for f in bus.forms("zh")}
    assert {"governance.undo", "governance.resolve_decision"} <= names
    assert {"governance.records", "governance.pending_decisions",
            "governance.undoables"} <= set(composer.queries())
    assert "governance" in composer.migration_sets()


def test_gate_section_defaults() -> None:
    """配置段的默认值。"""
    section = config().v1.gate
    assert section.sweep_hour == 3
    assert section.undo_timeout_seconds == 30.0
