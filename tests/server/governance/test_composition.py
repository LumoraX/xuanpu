"""治理线的组合模块：接得上、交出三个端口、登记命令与迁移集合。"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict

import server.kernel.events.registry as event_registry
from server.composition import compose_all
from server.contexts.governance.api import GovernanceApi
from server.contexts.governance.application.gate_service import GovernedGate
from server.kernel.commands import CommandBus
from server.kernel.gate.ports import Gate, UndoRegistry
from tests.server.test_v1_wiring import config

if TYPE_CHECKING:
    import pytest

FORGOTTEN = "memory.AssertionForgotten"


class _Throwaway(BaseModel):
    """一次性的事件模型，只在测试里借用「忘掉了」这个名字。"""

    model_config = ConfigDict(extra="forbid")

    kind: str


MODULES = ["server.composition.gate", "tests.fakes.composition_filler"]


def test_gate_module_composes_and_provides(monkeypatch: pytest.MonkeyPatch) -> None:
    """收尾成功；Gate 是真闸门，撤回与治理端口都交出了，总线里有治理命令。"""
    monkeypatch.setitem(event_registry._REGISTRY, FORGOTTEN, _Throwaway)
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


def _forgotten_bindings(composer: object) -> list[str]:
    """订阅了「忘掉了」事件的处理器名。"""
    return [b.name for b in composer._events if b.type == FORGOTTEN]  # type: ignore[attr-defined]


def test_forgotten_subscription_present_when_event_registered(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """事件类型登记了：订阅在。"""
    monkeypatch.setitem(event_registry._REGISTRY, FORGOTTEN, _Throwaway)
    composer = compose_all(config(), modules=MODULES)
    assert _forgotten_bindings(composer) == ["governance.forgotten"]


def test_forgotten_subscription_skipped_with_warning_when_absent(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """事件类型还没登记：不订阅，并留一条警告。"""
    monkeypatch.delitem(event_registry._REGISTRY, FORGOTTEN, raising=False)
    with caplog.at_level(logging.WARNING, logger="server.composition.gate"):
        composer = compose_all(config(), modules=MODULES)
    assert _forgotten_bindings(composer) == []
    assert any(FORGOTTEN in r.getMessage() for r in caplog.records)
