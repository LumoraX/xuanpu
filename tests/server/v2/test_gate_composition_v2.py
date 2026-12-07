"""闸门组合模块的第二版接线（W3-0 契约稿第 3.3、4.3、12.2 节；开工前评审 R3）。

第二版开着：真闸门用第二版表、与命令总线共用组合根的同一把钥匙（钥匙不进端口表），交出
``DeferredStore``，登记门后执行的六个绑定；关着：一样都不接。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

import pytest

import server.kernel.events.registry as event_registry
from server.composition import Composer, compose_all, import_event_modules
from server.contexts.governance.application.gate_service import GovernedGate
from server.contexts.memory.events import AssertionForgotten
from server.kernel.commands import CommandBus, InMemoryCommandBus
from server.kernel.commands_deferred import DeferredStore, DocumentDeferredStore
from server.kernel.config import ServerConfig
from server.kernel.gate.policy import R12_REASON
from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    Gate,
    GateFacts,
    GateRequest,
    GrantLookup,
    Origin,
    SilencePlanner,
)
from server.kernel.gate.seal import SealKey
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes.composition import fake_ports
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tests.fakes.gate import FakeSilence

BUTLER = scope_for("own_a", Actor("butler", "butler"))
MODULES = ["server.composition.gate", "tests.fakes.composition_filler"]
DEFERRED_BINDINGS = {
    ("governance.DecisionMade", "commands.deferred_run"),
    ("governance.SilenceSettled", "commands.deferred_run"),
    ("governance.DecisionMade", "commands.deferred_void"),
    ("governance.SilenceSettled", "commands.deferred_void"),
    ("governance.DecisionWithdrawn", "commands.deferred_void"),
    ("workflow.TimerFired", "commands.deferred_sweep"),
}


@pytest.fixture(autouse=True)
def _forgotten() -> Iterator[None]:
    """登记记忆线的「忘掉了」事件，免得组合时打警告。"""
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(event_registry._REGISTRY, "memory.AssertionForgotten", AssertionForgotten)
        yield


def _config(*, v2: bool, **segments: Any) -> ServerConfig:
    """第一版开、第二版按参数、第三版显式关的配置（本文件专测第二版接线）；``segments`` 是各段的覆盖。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s="},
        "primary_master_key": "k1", "v1": {"enabled": True},
        "v2": {"enabled": v2, **segments}, "v3": {"enabled": False}})


def _deferred_bindings(composer: Composer) -> set[tuple[str, str]]:
    """名字以 ``commands.deferred`` 开头的事件绑定。"""
    return {(b.type, b.name) for b in composer._events  # noqa: SLF001
            if b.name.startswith("commands.deferred")}


def _compose_without_fake_bus(config: ServerConfig,
                              without: frozenset[type[Any]] = frozenset()) -> Composer:
    """闸门组合模块加假实现，但不给假总线：收尾时由组合根自己造总线（生产就是这样）。

    ``without`` 里的端口也不补（模拟那条线还没合入）。
    """
    composer = Composer(config.v1, server=config, v2=config.v2)
    import_event_modules()
    from server.composition import gate as gate_module

    gate_module.compose(composer)
    taken = set(composer.ports()) | composer.promised_ports()
    for port_type, impl in fake_ports(v2=composer.v2_active()).items():
        if port_type not in taken and port_type is not CommandBus and port_type not in without:
            composer.provide(port_type, impl)
    composer.finish()
    return composer


def test_v2_on_wires_deferred_and_shares_key() -> None:
    """第二版开着：暂存端口、第二版总线、总线与闸门同一把钥匙、钥匙不在端口表里、六个绑定。"""
    composer = _compose_without_fake_bus(_config(v2=True))
    assert isinstance(composer.port(DeferredStore), DocumentDeferredStore)
    bus = cast("InMemoryCommandBus", composer.port(CommandBus))
    gate = cast("GovernedGate", composer.port(Gate))
    assert isinstance(bus, InMemoryCommandBus) and isinstance(gate, GovernedGate)
    assert bus._v2 is True  # noqa: SLF001
    assert gate._table == "v2"  # noqa: SLF001
    key = composer.seal_key()
    assert isinstance(key, SealKey)
    assert bus._seal_key is gate._seal_key is key  # noqa: SLF001
    assert bus._deferred is composer.port(DeferredStore)  # noqa: SLF001
    assert SealKey not in composer.ports()
    assert all(not isinstance(v, SealKey) for v in composer.ports().values())
    assert _deferred_bindings(composer) == DEFERRED_BINDINGS
    assert gate._grants is not None and gate._silence is not None  # noqa: SLF001


def test_v2_segments_off_no_grants_or_silence() -> None:
    """授权、久不回两段关着：真闸门不注入这两个端口。"""
    composer = _compose_without_fake_bus(_config(v2=True, grants={"enabled": False},
                                                 silence={"enabled": False}))
    gate = cast("GovernedGate", composer.port(Gate))
    assert (gate._table, gate._grants, gate._silence) == ("v2", None, None)  # noqa: SLF001


def test_v2_on_with_filler_composes() -> None:
    """补齐模块在后：收尾成功，暂存端口仍是真的。"""
    composer = compose_all(_config(v2=True), modules=MODULES)
    assert isinstance(composer.port(DeferredStore), DocumentDeferredStore)


def test_v2_off_wires_nothing() -> None:
    """第二版关着：没有暂存端口、没有门后执行的处理器、闸门第一版表、组合根没有钥匙。"""
    composer = compose_all(_config(v2=False), modules=MODULES)
    assert DeferredStore not in composer.ports()
    assert _deferred_bindings(composer) == set()
    assert cast("GovernedGate", composer.port(Gate))._table == "v1"  # noqa: SLF001
    with pytest.raises(RuntimeError):
        composer.seal_key()
    bare = _compose_without_fake_bus(_config(v2=False))
    assert cast("InMemoryCommandBus", bare.port(CommandBus))._v2 is False  # noqa: SLF001


def _oc_request() -> GateRequest:
    """管家拟的对外消息，打算久不回就办；干净、没有授权可用时落 R12。"""
    return GateRequest(
        scope=BUTLER, effect=EffectClass.OUTWARD, action="demo.send", target="c:zhou",
        input_labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED, summary="发消息",
        change="create", on_silence="do",
        facts=GateFacts(counterparty=(Counterparty("c:zhou", "老周"),), content=("周五可以",),
                        channel="message"))


async def test_segments_on_without_ports_start_and_confirm(
        caplog: pytest.LogCaptureFixture) -> None:
    """授权、久不回两段开着却没人交出端口：照常起，各记一条 WARNING，对外请求 R12、不给等到几点。"""
    caplog.set_level(logging.WARNING, logger="server.composition.gate")
    composer = _compose_without_fake_bus(_config(v2=True),
                                         without=frozenset({GrantLookup, SilencePlanner}))
    assert "grants 段开着但没有 GrantLookup 实现" in caplog.text
    assert "silence 段开着但没有 SilencePlanner 实现" in caplog.text
    gate = cast("GovernedGate", composer.port(Gate))
    decision = await gate.decide(_oc_request())
    assert (decision.verdict, decision.reason, decision.wait_until) == (
        "confirm", R12_REASON, None)


async def test_segments_on_with_ports_used(caplog: pytest.LogCaptureFixture) -> None:
    """两段的端口都交出了：不记 WARNING，判定时用上（假久不回被问到）。"""
    caplog.set_level(logging.WARNING, logger="server.composition.gate")
    composer = _compose_without_fake_bus(_config(v2=True))
    assert "段开着但没有" not in caplog.text
    silence = cast("FakeSilence", composer.port(SilencePlanner))
    gate = cast("GovernedGate", composer.port(Gate))
    decision = await gate.decide(_oc_request())
    assert decision.verdict == "confirm"
    assert len(silence.calls) == 1
    assert gate._grants is not None and gate._grants() is composer.port(GrantLookup)  # noqa: SLF001
