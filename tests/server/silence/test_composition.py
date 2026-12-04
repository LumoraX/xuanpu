"""组合模块 ``silence`` 的接线（设计稿第 4 节、第 6.1 节第 15 条）。"""

from __future__ import annotations

from server.composition import Composer, compose_all, import_event_modules, silence
from server.contexts.governance.application.decision_notify import DecisionWording
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.governance.silence.application.planner import SettingsSilencePlanner
from server.contexts.governance.silence.application.wording import SilenceWording
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.silence.extension import SilenceExtension
from server.kernel.gate.ports import Gate, SilencePlanner
from tests.fakes.gate import FakeSilence
from tests.server.silence.composed import composed
from tests.server.test_v2_wiring import FILLER, config, handler_names

COMMANDS = {"silence.update_settings", "silence.hold"}
QUERIES = {"silence.settings", "silence.watches"}


def _bare(**kw: bool) -> Composer:
    """只调本线组合模块。"""
    cfg = config(**kw)  # type: ignore[arg-type]
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2)
    import_event_modules()
    silence.compose(composer)
    return composer


def test_off_registers_nothing() -> None:
    """第二版关、或段关：一样都不登记。"""
    for composer in (_bare(v2=False), _bare(v2=True, silence=False)):
        assert composer.ports() == {}
        assert not set(composer.commands()) & COMMANDS
        assert not set(composer.queries()) & QUERIES
        assert "governance.silence" not in handler_names(composer)
        assert composer.extensions(StewardExtension) == ()
        assert composer.extensions(DecisionWording) == ()


def test_on_registers_everything() -> None:
    """段开着：规划、措辞、命令、查询、处理器、扩展都在。"""
    composer = _bare(v2=True)
    assert isinstance(composer.ports()[SilencePlanner], SettingsSilencePlanner)
    assert [type(x) for x in composer.extensions(DecisionWording)] == [SilenceWording]
    assert [type(x) for x in composer.extensions(StewardExtension)] == [SilenceExtension]
    assert COMMANDS <= set(composer.commands()) and QUERIES <= set(composer.queries())
    assert "governance.silence" in handler_names(composer)


def test_overridden_planner_skips_segment() -> None:
    """``SilencePlanner`` 被覆盖：整段不登记。"""
    cfg = config(v2=True)
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2, overrides={SilencePlanner: FakeSilence()})
    silence.compose(composer)
    assert not set(composer.commands()) & COMMANDS


def test_gate_gets_real_planner_when_on_none_when_off() -> None:
    """全组合：段开着闸门取到真规划器；段关着闸门的久不回注入为 None。"""
    on = compose_all(config(v2=True), modules=["server.composition.gate",
                                               "server.composition.silence", FILLER])
    gate_on = on.port(Gate)
    assert isinstance(gate_on, GovernedGate) and gate_on._silence is not None  # noqa: SLF001
    assert isinstance(gate_on._silence(), SettingsSilencePlanner)  # noqa: SLF001
    off = compose_all(config(v2=True, silence=False),
                      modules=["server.composition.gate", "server.composition.silence", FILLER])
    gate_off = off.port(Gate)
    assert isinstance(gate_off, GovernedGate) and gate_off._silence is None  # noqa: SLF001


async def test_composed_world_uses_real_planner() -> None:
    """集成用的组合根：闸门是真闸门、规划是真的。"""
    world = await composed()
    gate_ = world.composer.port(Gate)
    assert isinstance(gate_, GovernedGate)
    assert isinstance(world.composer.port(SilencePlanner), SettingsSilencePlanner)
