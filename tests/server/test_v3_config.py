"""第三版开关 ``ServerConfig.v3`` 与七个配置段（W4-0 契约稿第 10.1 节）。"""

from __future__ import annotations

import base64
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from server.kernel.config import ConfigError, parse_config
from server.kernel.config_sections import V1Config, V2Config
from server.kernel.config_sections.v3 import V3_SEGMENTS, V3Config, v3_active
from server.kernel.config_sections.v3_organization import OrganizationSection

KEY = base64.b64encode(b"k" * 32).decode()
VARIABLES: dict[str, str] = {}


def minimal_yaml(**sections: Any) -> str:
    """最小合法配置（带 ``models``，第一版关着也能加载），``sections`` 按顶层键覆盖。"""
    data: dict[str, Any] = {
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "models": {"base_url": "http://gateway:4000/v1", "api_key": "sk",
                   "tiers": {"fast": {"model": "s"}, "balanced": {"model": "m"},
                             "deep": {"model": "l"}}},
    }
    data.update(sections)
    return yaml.safe_dump(data, allow_unicode=True)


def test_segments_order_exact() -> None:
    """七个段的名字与顺序逐字。"""
    assert V3_SEGMENTS == ("federation", "organization", "compartments", "market", "plugin_host",
                           "evolution", "learning")


@pytest.mark.v3_off
def test_v3_default_off_segments_default_on() -> None:
    """不写 ``v3`` 段：总开关关着，各段开关默认开。"""
    cfg = parse_config(minimal_yaml(), variables=VARIABLES)
    assert cfg.v3.enabled is False
    assert all(cfg.v3.segment(s).enabled for s in V3_SEGMENTS)


def test_segment_unknown_raises_keyerror() -> None:
    """不认识的段名抛 ``KeyError``，不交回空段。"""
    with pytest.raises(KeyError, match="nope"):
        V3Config().segment("nope")


@pytest.mark.parametrize(("v1", "v2", "v3", "seg_off", "segment", "expected"), [
    (True, True, False, None, None, False),
    (True, True, True, None, None, True),
    (False, True, True, None, None, False),
    (True, False, True, None, None, False),
    (True, True, True, "market", "market", False),
    (True, True, True, "market", "federation", True),
    (True, False, True, None, "federation", False),
])
def test_v3_active_matrix(v1: bool, v2: bool, v3: bool, seg_off: str | None,
                          segment: str | None, expected: bool) -> None:
    """生效 = 第一版开 且 第二版开 且 第三版开（且该段开）。"""
    sections: dict[str, Any] = {seg_off: {"enabled": False}} if seg_off else {}
    config = V3Config.model_validate({"enabled": v3, **sections})
    assert v3_active(V1Config(enabled=v1), V2Config(enabled=v2), config, segment) is expected


def test_v3_active_unknown_segment_raises_even_when_off() -> None:
    """段名拼错抛 ``KeyError``，开关全关也不吞。"""
    with pytest.raises(KeyError, match="markt"):
        v3_active(V1Config(enabled=False), V2Config(enabled=False), V3Config(), "markt")


@pytest.mark.parametrize(("v1", "v2"), [(True, False), (False, False)])
def test_v3_requires_v1_and_v2_when_explicit(v1: bool, v2: bool) -> None:
    """显式开第三版而第一版或第二版关着：拒绝加载。"""
    with pytest.raises(ConfigError, match="第三版建在第一、二版上：先开 v1.enabled 与 v2.enabled"):
        parse_config(minimal_yaml(v1={"enabled": v1}, v2={"enabled": v2}, v3={"enabled": True}),
                     variables=VARIABLES)


def test_v3_explicit_on_with_v1_v2_on_loads() -> None:
    """第一、二、三版都显式开：照常加载且生效。"""
    cfg = parse_config(minimal_yaml(v2={"enabled": True}, v3={"enabled": True}),
                       variables=VARIABLES)
    assert v3_active(cfg.v1, cfg.v2, cfg.v3) is True


def test_v2_off_without_explicit_v3_enabled_loads() -> None:
    """第二版关着、``v3`` 段只写了段（没写总开关）：照常加载，第三版不生效。"""
    cfg = parse_config(minimal_yaml(v2={"enabled": False}, v3={"market": {"enabled": True}}),
                       variables=VARIABLES)
    assert v3_active(cfg.v1, cfg.v2, cfg.v3) is False


def test_initial_values_exact() -> None:
    """各段初始值与契约稿第 10.1 节表格逐字。"""
    v3 = V3Config()
    f = v3.federation
    assert (f.invite_ttl_hours, f.replay_window_seconds, f.outbox_max_retries,
            f.allow_http_loopback_only, f.butler_commands) == (72, 300, 5, True, ())
    o = v3.organization
    assert (o.max_active_goals, o.default_sla_hours, o.butler_commands) == \
        (5, 24, ("organization.dispatch_seat",))
    c = v3.compartments
    assert (c.purge_cache_on_exit, c.butler_commands) == \
        (True, ("compartments.respond_assignment",))
    m = v3.market
    assert (m.index_url, m.official_public_keys, m.mirror_dirs, m.fetch_timeout_seconds,
            m.max_archive_bytes, m.butler_commands) == \
        ("https://market.lumorax.ai/v1/index.json", (), (), 15, 20_000_000, ())
    p = v3.plugin_host
    assert (p.worker_idle_seconds, p.worker_call_timeout_seconds, p.browser_max_pages,
            p.sandbox_test_timeout_seconds, p.out_of_process_connections, p.butler_commands) == \
        (300, 30, 2, 30, True, ())
    e = v3.evolution
    assert (e.min_l3_closure, e.max_l3_over_proactive_delta, e.share_preview_ttl_minutes,
            e.butler_commands) == (0.80, 0.02, 30, ())
    lr = v3.learning
    assert (lr.repeat_threshold, lr.pattern_window_days, lr.max_proposals_per_week,
            lr.butler_commands) == (3, 14, 2, ())
    assert all(v3.segment(s).enabled for s in V3_SEGMENTS)


@pytest.mark.parametrize("bad", [0, 6])
def test_max_active_goals_bounds_rejected(bad: int) -> None:
    """生效目标上限只收 1–5（ADR 0032 第 15 条）。"""
    with pytest.raises(ValidationError, match="max_active_goals"):
        V3Config.model_validate({"organization": {"max_active_goals": bad}})


@pytest.mark.parametrize("edge", [1, 5])
def test_max_active_goals_edges_accepted(edge: int) -> None:
    """边界值本身收。"""
    assert OrganizationSection(max_active_goals=edge).max_active_goals == edge


def test_butler_commands_only_from_active_segments() -> None:
    """只拼生效段的命令；总开关关着交回空。"""
    assert V3Config(enabled=True).butler_commands() == ("organization.dispatch_seat",
                                                        "compartments.respond_assignment")
    off = V3Config(enabled=True, organization=OrganizationSection(enabled=False))
    assert off.butler_commands() == ("compartments.respond_assignment",)
    assert V3Config(enabled=False).butler_commands() == ()


def test_unknown_key_in_segment_rejected() -> None:
    """段里拼错的键拒收，错误指到键名。"""
    with pytest.raises(ConfigError, match="nope"):
        parse_config(minimal_yaml(v3={"market": {"nope": 1}}), variables=VARIABLES)


def test_unknown_segment_rejected() -> None:
    """``v3`` 下不认识的段拒收。"""
    with pytest.raises(ConfigError, match="markets"):
        parse_config(minimal_yaml(v3={"markets": {}}), variables=VARIABLES)
