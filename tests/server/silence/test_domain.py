"""久不回的领域纯函数（设计稿第 5.2、5.5 节；第 6.1 节第 1、2 条）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import time, timedelta

import pytest

from server.contexts.governance.silence.domain.due import due_verdict
from server.contexts.governance.silence.domain.plan import (
    QuietHours,
    SilenceLimits,
    plan_wait,
    quiet_span,
)
from server.contexts.governance.silence.domain.settings import SilenceSettings
from server.contexts.governance.silence.domain.texts import when_text
from server.kernel.gate.ports import EffectClass, Origin
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.server.silence.fixtures import FACTS, NOW, QUIET, SHANGHAI, sh, wait_request

LIMITS = SilenceLimits()


def plan(request=None, *, now=NOW, hours=24, enabled=True):  # type: ignore[no-untyped-def]
    """用默认线、上海静默时段算一次。"""
    return plan_wait(request or wait_request(), now=now,
                     settings=SilenceSettings(enabled=enabled, hours=hours), limits=LIMITS,
                     quiet=QUIET)


@pytest.mark.parametrize(("now", "deadline", "hours", "wait", "remind"), [
    (NOW, None, 24, sh(9, 15), sh(9, 13)),                  # 默认
    (NOW, sh(9, 10), 24, sh(9, 8), sh(8, 21, 45)),          # 期限，提醒挪到静默前
    (NOW, sh(8, 17, 40), 24, sh(8, 15, 40), None),          # 提醒太近
    (NOW, None, 4, sh(8, 19), sh(8, 17)),
    (NOW, None, 2, sh(8, 17), None),
])
def test_plan_examples(now, deadline, hours, wait, remind) -> None:  # type: ignore[no-untyped-def]
    """第 5.2 节的例子逐一到分钟。"""
    got = plan(wait_request(deadline=deadline), now=now, hours=hours)
    assert got is not None
    assert (got.wait_until, got.remind_at) == (wait, remind)


def test_plan_none_examples() -> None:
    """一直等的两例：整段在同一静默里；只剩 20 分钟。"""
    assert plan(wait_request(deadline=sh(9, 7, 30)), now=sh(8, 23)) is None
    assert plan(wait_request(deadline=sh(8, 17, 20))) is None


def test_plan_truncates_seconds() -> None:
    """等到的时刻截到整分钟。"""
    got = plan(now=NOW + timedelta(seconds=42))
    assert got is not None and got.wait_until == sh(9, 15)


@pytest.mark.parametrize("change", [
    {"input_labels": (OWNER_LABEL, EXTERNAL_LABEL)},
    {"origin": Origin.EXTERNAL_DERIVED},
    {"facts": replace(FACTS, answers="inv_1")},
    {"effect": EffectClass.MONEY},
    {"effect": EffectClass.APPROVAL},
    {"on_silence": None},
])
def test_never_waits(change: dict[str, object]) -> None:
    """七种不给期限的（第七种是设置关着，见下）。"""
    assert plan(wait_request(**change)) is None  # type: ignore[arg-type]


def test_disabled_never_waits() -> None:
    """设置关着：一直等。"""
    assert plan(enabled=False) is None


def test_quiet_span_shapes() -> None:
    """跨午夜、不跨午夜、没有静默时段。"""
    assert quiet_span(sh(8, 23), QUIET) == (sh(8, 22), sh(9, 8))
    assert quiet_span(sh(9, 7), QUIET) == (sh(8, 22), sh(9, 8))
    assert quiet_span(sh(9, 8), QUIET) is None
    day = QuietHours(SHANGHAI, time(12, 0), time(14, 0))
    assert quiet_span(sh(9, 13), day) == (sh(9, 12), sh(9, 14))
    assert quiet_span(sh(9, 11), day) is None
    assert quiet_span(sh(9, 13), QuietHours(SHANGHAI, time(8), time(8))) is None


def test_settings_hours_bounds() -> None:
    """时长 1–168。"""
    for bad in (0, 169):
        with pytest.raises(ValueError):
            SilenceSettings(hours=bad)
    assert SilenceSettings(hours=168).hours == 168


def _due(**kw):  # type: ignore[no-untyped-def]
    """默认能办的一次判断。"""
    args = {"now": sh(9, 15), "deadline": None, "on_silence": "do", "butler_edited": False,
            "late_by_seconds": 0.0, "hours": 24, "when": "15:00"}
    args.update(kw)
    return due_verdict(**args)


def test_due_rules() -> None:
    """D1–D5 各一例，第一条命中的为准。"""
    assert _due(deadline=sh(9, 15, 20)).rule == "D1"
    assert _due(deadline=sh(9, 15, 20)).kind == "withdraw"
    assert _due(late_by_seconds=30 * 3600).rule == "D2"
    assert _due(late_by_seconds=30 * 3600, deadline=sh(10, 9)).rule == "D5"
    assert _due(on_silence="skip").kind == "skip"
    assert _due(butler_edited=True).rule == "D4"
    done = _due()
    assert done.act and done.rule == "D5" and "15:00" in done.reason


def test_skip_never_becomes_act() -> None:
    """说好不办的，任何情况都不会变成办。"""
    for kw in ({}, {"late_by_seconds": 0.0}, {"deadline": sh(12, 0)}):
        assert not _due(on_silence="skip", **kw).act
    assert not _due(on_silence=None).act


def test_when_text() -> None:
    """同一天只写时刻；跨天写月日。"""
    assert when_text(sh(9, 15), tz=SHANGHAI, now=NOW, lang="zh") == "12月9日 15:00"
    assert when_text(sh(9, 15), tz=SHANGHAI, now=sh(9, 13), lang="zh") == "15:00"
    assert when_text(sh(9, 15), tz=SHANGHAI, now=NOW, lang="en") == "Dec 9 15:00"
