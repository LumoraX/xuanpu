"""组合根的第三版开关（W4-0b Task 1，契约稿第 10.1 节）。"""

from __future__ import annotations

import pytest

from server.composition import Composer, compose_all, declared_migration_sets
from server.kernel.config import ServerConfig
from server.kernel.config_sections import V1Config, V2Config, V3Config
from server.kernel.config_sections.v3_market import MarketSection

KEY = "a2V5LWtleS1rZXkta2V5LWtleS1rZXkta2V5LWtleS0="


def on() -> V1Config:
    """第一版开着的配置。"""
    return V1Config(enabled=True)


def server_config(**sections: object) -> ServerConfig:
    """最小完整配置，``sections`` 按顶层键覆盖。"""
    data: dict[str, object] = {
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True}}
    data.update(sections)
    return ServerConfig.model_validate(data)


@pytest.mark.v3_off
def test_v3_defaults_off() -> None:
    """不给 ``v3`` 时第三版关着，任何段都不生效。"""
    composer = Composer(on(), v2=V2Config(enabled=True))
    assert composer.v3_active() is False
    assert composer.v3_active("federation") is False


@pytest.mark.parametrize(("v1", "v2"), [(False, True), (True, False), (False, False)])
def test_v3_needs_v1_and_v2(v1: bool, v2: bool) -> None:
    """第一版或第二版关着时第三版不生效。"""
    composer = Composer(V1Config(enabled=v1), v2=V2Config(enabled=v2), v3=V3Config(enabled=True))
    assert composer.v3_active() is False
    assert composer.v3_active("market") is False


def test_segment_switch() -> None:
    """段开关只关那一段；``v3_section`` 取得到该段配置。"""
    composer = Composer(on(), v2=V2Config(enabled=True),
                        v3=V3Config(enabled=True, market=MarketSection(enabled=False)))
    assert composer.v3_active() is True
    assert composer.v3_active("market") is False
    assert composer.v3_active("federation") is True
    assert composer.v3_section("market").enabled is False
    assert composer.v3_section("organization").enabled is True


def test_unknown_segment_keyerror() -> None:
    """不认识的段名抛 ``KeyError``，开关关着也一样。"""
    for composer in (Composer(on(), v2=V2Config(enabled=True), v3=V3Config(enabled=True)),
                     Composer(V1Config(enabled=False))):
        with pytest.raises(KeyError):
            composer.v3_active("teleport")
        with pytest.raises(KeyError):
            composer.v3_section("teleport")


def test_v3_from_server_config() -> None:
    """不显式给 ``v3`` 时取完整配置里的；显式给的胜出。"""
    server = server_config(v2={"enabled": True}, v3={"enabled": True})
    assert Composer(server.v1, server=server).v3_active() is True
    assert Composer(server.v1, server=server, v3=V3Config(enabled=False)).v3_active() is False


def test_compose_all_passes_v3() -> None:
    """``compose_all`` 把配置里的 ``v3`` 交给组合根。"""
    server = server_config(v2={"enabled": True}, v3={"enabled": True})
    composer = compose_all(server, modules=["tests.fakes.composition"])
    assert composer.v3 == server.v3
    assert composer.v3_active() is True


def test_declared_migration_sets_unchanged_by_v3() -> None:
    """第三版不新增迁移集合（契约稿第 10.3 节）：开着与关着声明的集合相同。"""
    off = server_config(v2={"enabled": True})
    on_ = server_config(v2={"enabled": True}, v3={"enabled": True})
    assert declared_migration_sets(on_) == declared_migration_sets(off)
