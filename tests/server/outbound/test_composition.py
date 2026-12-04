"""对外的组合模块（N1 稿第 5.9 节；验收 #20 的命令部分）：段开着才登记，关着什么都不登记；
``context.yaml`` 与代码里的登记一致；没接对外目录、对外名义时明说。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest
import yaml

import server.kernel.events.registry as event_registry
from server.composition import Composer, compose_all, import_event_modules
from server.composition import outbound as outbound_module
from server.contexts.memory.events import AssertionForgotten
from server.contexts.outbound.adapters.directory import LedgerOutboundDirectory
from server.contexts.outbound.api import OutboundApi, OutwardNameSource
from server.contexts.outbound.application.views import OutboundReader
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.outbound.extension import OutboundExtension
from server.contexts.steward.outbound.outward_name import StewardOutwardName
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.connectors.outbound import OutboundDirectory
from tests.fakes.composition import wire

if TYPE_CHECKING:
    from collections.abc import Iterator

MODULES = ["server.composition.outbound", "tests.fakes.composition_filler"]
CONTEXT_YAML = Path(__file__).resolve().parents[3] / "server/contexts/outbound/context.yaml"


@pytest.fixture(autouse=True)
def _forgotten() -> Iterator[None]:
    """登记记忆线的「忘掉了」事件，免得组合时打警告。"""
    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(event_registry._REGISTRY, "memory.AssertionForgotten", AssertionForgotten)
        yield


def _config(*, v2: bool, **segments: Any) -> ServerConfig:
    """第一版开、第二版按参数的配置；``segments`` 是各段的覆盖。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s="},
        "primary_master_key": "k1", "v1": {"enabled": True},
        "v2": {"enabled": v2, **segments}})


def _outbound_bindings(composer: Composer) -> set[tuple[str, str]]:
    """本上下文登记的（事件类型，处理器名）。"""
    return {(b.type, b.name) for b in composer._events  # noqa: SLF001
            if b.name.startswith("outbound.")}


@pytest.mark.parametrize("config", [
    _config(v2=False), _config(v2=True, outbound={"enabled": False})])
def test_off_registers_nothing(config: ServerConfig) -> None:
    """第二版或对外段关着：0 条 outbound.* 命令、查询、处理器，不交出 OutboundApi。"""
    composer = compose_all(config, modules=MODULES)
    assert [n for n in composer.commands() if n.startswith("outbound.")] == []
    assert [n for n in composer.queries() if n.startswith("outbound.")] == []
    assert _outbound_bindings(composer) == set()
    assert OutboundApi not in composer.ports()
    assert composer.extensions(StewardExtension) == ()  # type: ignore[type-abstract]


def test_on_registers_everything(caplog: pytest.LogCaptureFixture) -> None:
    """开着：八条命令进「更多」、三条查询、九个订阅、交出 OutboundApi；对外名义是读管家档案的真实现，
    管家扩展登记了一个。"""
    with caplog.at_level(logging.WARNING, logger="server.composition.outbound"):
        composer = compose_all(_config(v2=True), modules=MODULES)
    bus = cast("CommandBus", composer.port(CommandBus))
    forms = {f.command: f.section for f in bus.forms("zh") if f.command.startswith("outbound.")}
    assert len(forms) == 8 and set(forms.values()) == {"connections", "calendar"}
    assert {n for n in composer.queries() if n.startswith("outbound.")} == {
        "outbound.drafts", "outbound.invitations", "outbound.sent"}
    assert len(_outbound_bindings(composer)) == 9
    assert isinstance(composer.port(OutboundApi), OutboundReader)
    assert isinstance(composer.port(OutwardNameSource), StewardOutwardName)
    assert not any("OutwardNameSource" in r.getMessage() for r in caplog.records)
    [ext] = composer.extensions(StewardExtension)  # type: ignore[type-abstract]
    assert isinstance(ext, OutboundExtension)
    assert not any("OutboundDirectory" in r.getMessage() for r in caplog.records)


def test_missing_channel_senders_warns(caplog: pytest.LogCaptureFixture) -> None:
    """交出真目录；连接侧发送器还没接上：收尾时记 WARNING（发送按渠道没连失败，不假装发了）。"""
    config = _config(v2=True)
    composer = Composer(config.v1, server=config, v2=config.v2)
    import_event_modules()
    outbound_module.compose(composer)
    wire(composer, without={OutboundDirectory}, v2=True)
    with caplog.at_level(logging.WARNING, logger="server.composition.outbound"):
        composer.finish()
    assert any("ChannelSenders" in r.getMessage() for r in caplog.records)
    assert isinstance(composer.port(OutboundDirectory), LedgerOutboundDirectory)


def test_context_yaml_matches_registration() -> None:
    """context.yaml 的命令、查询、订阅与代码里登记的一致；事件都登记过。"""
    raw = yaml.safe_load(CONTEXT_YAML.read_text("utf-8"))
    composer = compose_all(_config(v2=True), modules=MODULES)
    assert set(raw["commands"]) == {n for n in composer.commands() if n.startswith("outbound.")}
    assert set(raw["queries"]) == {n for n in composer.queries() if n.startswith("outbound.")}
    assert set(raw["subscribes"]) == {t for t, _ in _outbound_bindings(composer)}
    for name in raw["events"]:
        event_registry.registered(name)
