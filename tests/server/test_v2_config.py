"""第二版开关 ``ServerConfig.v2`` 与七个配置段（W3-0 契约稿第 12.1 节）。"""

from __future__ import annotations

import base64
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from server.kernel.config import ConfigError, parse_config
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.v2 import V2_SEGMENTS, V2Config, v2_active
from server.kernel.config_sections.v2_inquiry import InquirySection
from server.kernel.config_sections.v2_push import PushSection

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
    assert V2_SEGMENTS == ("outbound", "grants", "silence", "inquiry", "relation_map", "push",
                           "research")


@pytest.mark.v2_off
def test_v2_default_off_segments_default_on() -> None:
    """不写 ``v2`` 段：总开关关着，各段开关默认开。"""
    cfg = parse_config(minimal_yaml(), variables=VARIABLES)
    assert cfg.v2.enabled is False
    assert all(cfg.v2.segment(s).enabled for s in V2_SEGMENTS)


def test_segment_unknown_raises_keyerror() -> None:
    """不认识的段名抛 ``KeyError``，不交回空段。"""
    with pytest.raises(KeyError, match="nope"):
        V2Config().segment("nope")


@pytest.mark.parametrize(("v1", "v2", "seg_off", "segment", "expected"), [
    (True, False, None, None, False), (True, True, None, None, True),
    (False, True, None, None, False), (True, True, "push", "push", False),
    (True, True, "push", "grants", True)])
def test_v2_active_matrix(v1: bool, v2: bool, seg_off: str | None, segment: str | None,
                          expected: bool) -> None:
    """生效 = 第一版开 且 第二版开（且该段开）。"""
    sections: dict[str, Any] = {seg_off: {"enabled": False}} if seg_off else {}
    config = V2Config.model_validate({"enabled": v2, **sections})
    assert v2_active(V1Config(enabled=v1), config, segment) is expected


def test_v2_active_unknown_segment_raises_even_when_off() -> None:
    """段名拼错抛 ``KeyError``，开关关着也不吞。"""
    with pytest.raises(KeyError, match="pushh"):
        v2_active(V1Config(enabled=False), V2Config(), "pushh")


def test_v2_requires_v1_when_explicit() -> None:
    """显式开第二版而第一版关着：拒绝加载。"""
    with pytest.raises(ConfigError, match="第二版建在第一版上：先开 v1.enabled"):
        parse_config(minimal_yaml(v1={"enabled": False}, v2={"enabled": True}),
                     variables=VARIABLES)


def test_v1_off_without_explicit_v2_enabled_loads() -> None:
    """第一版关着、``v2`` 段只写了段（没写总开关）：照常加载，第二版不生效。"""
    cfg = parse_config(minimal_yaml(v1={"enabled": False}, v2={"push": {"enabled": True}}),
                       variables=VARIABLES)
    assert v2_active(cfg.v1, cfg.v2) is False


def test_initial_values_exact() -> None:
    """各段初始值与契约稿第 12.1 节表格逐字。"""
    v2 = V2Config()
    assert v2.outbound.butler_commands == ("outbound.edit_draft",)
    assert (v2.grants.default_days, v2.grants.max_days, v2.grants.expiry_notice_days) == (90, 365, 7)
    assert v2.grants.butler_commands == ()
    assert (v2.silence.default_hours, v2.silence.deadline_margin_hours,
            v2.silence.remind_before_hours, v2.silence.min_wait_minutes) == (24, 2, 2, 30)
    assert (v2.inquiry.max_searches, v2.inquiry.max_reads, v2.inquiry.watch_min_interval_hours,
            v2.inquiry.butler_commands) == (3, 5, 24, ("inquiry.open",))
    r = v2.relation_map
    assert (r.max_hops, r.vector_max_rows, r.vector_dims, r.semantic_min_score,
            r.index_batches_per_run, r.cache_max_mb, r.context_timeout_seconds,
            r.embed_timeout_seconds, r.butler_commands) == \
        (3, 20000, 512, 0.30, 10, 256, 2.5, 2.5, ("memory.link",))
    p = v2.push
    assert (p.vapid_public_key, p.vapid_private_key, p.vapid_subject, p.ttl_seconds, p.vapid_tenant,
            p.vapid_secret_name, p.max_devices, p.max_per_hour, p.recheck_seconds) == \
        (None, None, None, 3600, "operator", "push-vapid-private", 10, 30, 90)
    assert p.endpoint_hosts == ("fcm.googleapis.com", "updates.push.services.mozilla.com",
                                "web.push.apple.com", "*.push.apple.com", "*.notify.windows.com")
    assert (v2.research.web_read_max_bytes, v2.research.web_read_timeout_seconds,
            v2.research.consult_max_artisans) == (2_000_000, 10, 4)
    assert all(v2.segment(s).enabled for s in V2_SEGMENTS)


def test_push_private_key_is_secret() -> None:
    """VAPID 私钥是 ``SecretStr``：打印配置不露原文。"""
    push = PushSection(vapid_private_key="raw-private")  # type: ignore[arg-type]
    assert "raw-private" not in repr(push)
    assert push.vapid_private_key is not None
    assert push.vapid_private_key.get_secret_value() == "raw-private"


@pytest.mark.parametrize(("seg", "field", "bad"), [
    ("silence", "default_hours", 0), ("silence", "default_hours", 169),
    ("relation_map", "vector_max_rows", 999), ("relation_map", "vector_max_rows", 100001)])
def test_bounds_rejected(seg: str, field: str, bad: int) -> None:
    """数值约束：``default_hours`` 1–168，``vector_max_rows`` 1,000–100,000。"""
    with pytest.raises(ValidationError, match=field):
        V2Config.model_validate({seg: {field: bad}})


@pytest.mark.parametrize(("seg", "field", "edge"), [
    ("silence", "default_hours", 1), ("silence", "default_hours", 168),
    ("relation_map", "vector_max_rows", 1000), ("relation_map", "vector_max_rows", 100000)])
def test_bounds_edges_accepted(seg: str, field: str, edge: int) -> None:
    """边界值本身收。"""
    config = V2Config.model_validate({seg: {field: edge}})
    assert getattr(config.segment(seg), field) == edge


def test_butler_commands_only_from_active_segments() -> None:
    """只拼生效段的命令；总开关关着交回空。"""
    assert V2Config(enabled=True).butler_commands() == ("outbound.edit_draft", "inquiry.open",
                                                        "memory.link")
    off = V2Config(enabled=True, inquiry=InquirySection(enabled=False))
    assert off.butler_commands() == ("outbound.edit_draft", "memory.link")
    assert V2Config(enabled=False).butler_commands() == ()


def test_unknown_key_in_segment_rejected() -> None:
    """段里拼错的键拒收，错误指到键名。"""
    with pytest.raises(ConfigError, match="nope"):
        parse_config(minimal_yaml(v2={"outbound": {"nope": 1}}), variables=VARIABLES)


def test_unknown_segment_rejected() -> None:
    """``v2`` 下不认识的段拒收。"""
    with pytest.raises(ConfigError, match="outbond"):
        parse_config(minimal_yaml(v2={"outbond": {}}), variables=VARIABLES)
