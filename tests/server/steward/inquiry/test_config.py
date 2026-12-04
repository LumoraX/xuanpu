"""配置段 ``v2.inquiry``：设计稿第 4 节加的字段与间隔下限。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.kernel.config_sections.v2_inquiry import InquirySection


def test_defaults() -> None:
    """缺省值照设计稿。"""
    s = InquirySection()
    assert (s.max_searches, s.max_reads, s.watch_min_interval_hours) == (3, 5, 24)
    assert (s.max_gap_per_day, s.max_watches, s.watch_default_days, s.watch_max_days) == \
        (5, 10, 30, 90)
    assert (s.check_timeout_seconds, s.background_timeout_seconds) == (45, 120)
    assert s.butler_commands == ("inquiry.open",)


def test_watch_interval_at_least_a_day() -> None:
    """间隔只收 ≥ 24 小时。"""
    assert InquirySection(watch_min_interval_hours=48).watch_min_interval_hours == 48
    with pytest.raises(ValidationError):
        InquirySection(watch_min_interval_hours=23)
