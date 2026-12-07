"""第 4 波七条线的空组合模块与路由的段开关判断（W4-0 契约稿第 10.1、12.1 节）。"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from server.api.v2 import _v3
from server.composition import CORE_MIGRATION_SET, Composer, lane_modules
from server.kernel.config_sections import V1Config, V2Config, V3Config
from tests.fakes import composition_filler

SEGMENT_MODULES = {"federation": "server.composition.federation",
                   "organization": "server.composition.organization",
                   "compartments": "server.composition.compartments",
                   "market": "server.composition.market",
                   "plugin_host": "server.composition.plugin_host",
                   "evolution": "server.composition.evolution",
                   "learning": "server.composition.learning"}


def composer_for(*, v2_on: bool = True, v3_on: bool,
                 segments: dict[str, Any] | None = None) -> Composer:
    """第一版显式开着、第二、三版按参数开关的组合根（不受测试开关改默认值的影响）。"""
    v2 = V2Config(enabled=v2_on)
    v3 = V3Config.model_validate({"enabled": v3_on, **(segments or {})})
    return Composer(V1Config(enabled=True), v2=v2, v3=v3)


# 已合入真实现的段：第三版关着仍须零登记，开着时不再断言为空壳。
IMPLEMENTED_SEGMENTS = frozenset({
    "federation", "organization", "compartments", "market", "plugin_host", "evolution", "learning",
})


@pytest.mark.parametrize("v3_on", [False, True])
@pytest.mark.parametrize("segment", list(SEGMENT_MODULES))
def test_empty_module_registers_nothing(segment: str, v3_on: bool) -> None:
    """关着一律什么都不登记；还没填实的空壳开着也什么都不登记。"""
    composer = composer_for(v3_on=v3_on)
    importlib.import_module(SEGMENT_MODULES[segment]).compose(composer)
    assert composer.migration_sets() == (CORE_MIGRATION_SET,)
    if not v3_on or segment not in IMPLEMENTED_SEGMENTS:
        assert composer.ports() == {}
        assert composer.commands() == {}
        assert composer.queries() == {}
    else:
        assert composer.ports() or composer.commands() or composer.queries()


def test_lane_modules_include_v3_modules() -> None:
    """七个空壳都在 ``lane_modules()`` 里，``compose_all`` 会按文件名顺序调到。"""
    assert set(SEGMENT_MODULES.values()) <= set(lane_modules())


def test_route_helper() -> None:
    """路由判断转调 ``Composer.v3_active``：段关着、第二版关着交回假，段名拼错抛 ``KeyError``。"""
    on = composer_for(v3_on=True)
    assert _v3.v3_active(on, "market") is True
    off_seg = composer_for(v3_on=True, segments={"market": {"enabled": False}})
    assert _v3.v3_active(off_seg, "market") is False
    assert _v3.v3_active(off_seg, "federation") is True
    assert _v3.v3_active(composer_for(v3_on=False), "market") is False
    assert _v3.v3_active(composer_for(v2_on=False, v3_on=True), "market") is False
    with pytest.raises(KeyError):
        _v3.v3_active(on, "nope")
    with pytest.raises(KeyError):
        _v3.v3_active(composer_for(v3_on=False), "nope")


V3_FAKE_PORTS = {"OrgAdminVerifier", "CompartmentAccess", "FederationIdentity", "FederationOutbox",
                 "FederationInbox", "MembershipRegistry", "OrganizationApi", "CompartmentsApi",
                 "MarketCatalogPort", "OwnerPluginHost", "SandboxTestRunner", "EvolutionApi"}


@pytest.mark.parametrize("v3_on", [False, True])
def test_filler_adds_v3_fakes_only_when_v3_active(v3_on: bool) -> None:
    """补端口的假实现模块：第三版生效时补齐十二个新端口，关着时一个都不补（与合并前相同）。"""
    composer = composer_for(v3_on=v3_on)
    composition_filler.compose(composer)
    names = {port.__name__ for port in composer.ports()}
    if v3_on:
        assert V3_FAKE_PORTS <= names
    else:
        assert not V3_FAKE_PORTS & names
