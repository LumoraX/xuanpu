"""组合根的第二版开关与扩展登记表（W3-0 契约稿第 12.2 节）。"""

from __future__ import annotations

from typing import Protocol

import pytest

from server.composition import Composer, compose_all
from server.kernel.config import ServerConfig
from server.kernel.config_sections import V1Config, V2Config
from server.kernel.config_sections.v2_grants import GrantsSection

KEY = "a2V5LWtleS1rZXkta2V5LWtleS1rZXkta2V5LWtleS0="


class Proto(Protocol):
    """测试用的扩展点协议。"""


class Other(Protocol):
    """另一种扩展点协议。"""


def on() -> V1Config:
    """第一版开着的配置。"""
    return V1Config(enabled=True)


@pytest.mark.v2_off
def test_v2_defaults_off() -> None:
    """不给 ``v2`` 时第二版关着，任何段都不生效。"""
    composer = Composer(on())
    assert composer.v2_active() is False
    assert composer.v2_active("outbound") is False


def test_v2_needs_v1() -> None:
    """第一版关着时第二版不生效。"""
    composer = Composer(V1Config(enabled=False), v2=V2Config(enabled=True))
    assert composer.v2_active() is False


def test_segment_switch() -> None:
    """段开关只关那一段。"""
    composer = Composer(on(), v2=V2Config(enabled=True, grants=GrantsSection(enabled=False)))
    assert composer.v2_active() is True
    assert composer.v2_active("grants") is False
    assert composer.v2_active("outbound") is True
    assert composer.v2_section("grants").enabled is False


def test_unknown_segment_keyerror() -> None:
    """不认识的段名抛 ``KeyError``。"""
    composer = Composer(on(), v2=V2Config(enabled=True))
    with pytest.raises(KeyError):
        composer.v2_active("teleport")
    with pytest.raises(KeyError):
        composer.v2_section("teleport")


def test_v2_from_server_config() -> None:
    """不显式给 ``v2`` 时取完整配置里的。"""
    server = ServerConfig.model_validate(
        {"data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
         "primary_master_key": "k1", "v1": {"enabled": True}, "v2": {"enabled": True}})
    assert Composer(server.v1, server=server).v2_active() is True
    assert Composer(server.v1, server=server, v2=V2Config(enabled=False)).v2_active() is False


def test_extend_order_and_kind() -> None:
    """按种类分开登记，同一种按登记先后交回；没登记过的交回空元组。"""
    composer = Composer(on())
    composer.extend(Proto, "b")
    composer.extend(Proto, "a")
    composer.extend(Other, "x")
    assert composer.extensions(Proto) == ("b", "a")
    assert composer.extensions(Other) == ("x",)
    assert composer.extensions(int) == ()


def test_extend_after_finish_raises() -> None:
    """收尾之后不能再登记扩展。"""
    composer = Composer(V1Config(enabled=False))
    composer.finish()
    with pytest.raises(RuntimeError):
        composer.extend(Proto, "late")


def test_compose_all_passes_v2() -> None:
    """``compose_all`` 把配置里的 ``v2`` 交给组合根。"""
    server = ServerConfig.model_validate(
        {"data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
         "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True},
         "v2": {"enabled": True}})
    composer = compose_all(server, modules=["tests.fakes.composition"])
    assert composer.v2_active() is True
