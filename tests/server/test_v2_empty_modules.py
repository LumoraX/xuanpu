"""第 3 波七条线的空组合模块与路由的段开关判断（W3-0 契约稿第 12.2、13.1 节）。"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from server.api.v2 import _v2
from server.composition import CORE_MIGRATION_SET, Composer, lane_modules
from server.kernel.config_sections import V1Config, V2Config

SEGMENT_MODULES = {"outbound": "server.composition.outbound",
                   "grants": "server.composition.grants",
                   "silence": "server.composition.silence",
                   "inquiry": "server.composition.inquiry",
                   "relation_map": "server.composition.relation_map",
                   "push": "server.composition.push",
                   "research": "server.composition.research"}
FILLED_SEGMENTS = {"outbound", "relation_map"}
"""已由各线填实的段：开着时会登记端口，空壳断言只对关着的一例成立（N1 填了 ``outbound``；
N5 的 ``relation_map`` 开着时另声明迁移集合 ``memory_vector``）。"""

FILLED = frozenset({"grants", "silence", "inquiry", "research", "relation_map", "push"})
"""已由各线接上真实现的段（N2：grants；N3：silence；N4：inquiry；N7：research；N5：relation_map；N6：push——这里的组合根
没有联系地址，推送不开、开着时也什么都不登记）；关着时仍什么都不登记。"""


def composer_for(*, v2_on: bool, segments: dict[str, Any] | None = None) -> Composer:
    """第一版显式开着、第二版按参数开关的组合根（不受测试开关改默认值的影响）。"""
    v2 = V2Config.model_validate({"enabled": v2_on, **(segments or {})})
    return Composer(V1Config(enabled=True), v2=v2)


@pytest.mark.parametrize("v2_on", [False, True])
@pytest.mark.parametrize("segment", list(SEGMENT_MODULES))
def test_empty_module_registers_nothing(segment: str, v2_on: bool) -> None:
    """空壳无论开关开没开都什么都不登记：没有端口，迁移集合只有 ``core``。"""
    if v2_on and segment in FILLED_SEGMENTS:
        pytest.skip("这一段已由归属线填实，开着时的登记由该线自己的测试管")
    composer = composer_for(v2_on=v2_on)
    importlib.import_module(SEGMENT_MODULES[segment]).compose(composer)
    assert composer.migration_sets() == (CORE_MIGRATION_SET,)
    if v2_on and segment in FILLED:
        return  # 已接上真实现的段开着时交出本线端口，各线自己的接线用例另查
    assert composer.ports() == {}


def test_lane_modules_include_v2_modules() -> None:
    """七个空壳都在 ``lane_modules()`` 里，``compose_all`` 会按文件名顺序调到。"""
    assert set(SEGMENT_MODULES.values()) <= set(lane_modules())


def test_route_helper() -> None:
    """路由判断转调 ``Composer.v2_active``：段关着交回假，段名拼错抛 ``KeyError``。"""
    on = composer_for(v2_on=True)
    assert _v2.v2_active(on, "push") is True
    off_seg = composer_for(v2_on=True, segments={"push": {"enabled": False}})
    assert _v2.v2_active(off_seg, "push") is False
    assert _v2.v2_active(off_seg, "grants") is True
    assert _v2.v2_active(composer_for(v2_on=False), "push") is False
    with pytest.raises(KeyError):
        _v2.v2_active(on, "nope")
