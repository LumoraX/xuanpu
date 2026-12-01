"""默认魂的文本：七条素养、证据分级与克制的数量。"""

from __future__ import annotations

import re

from server.contexts.steward.domain.soul import DEFAULT_SOUL_PATH


def test_default_soul_has_seven_and_grading() -> None:
    """标题不变；恰好七条编号；含证据分级与「一到三件」；不含租户时代说法。"""
    text = DEFAULT_SOUL_PATH.read_text(encoding="utf-8")
    assert text.startswith("# 玄圃管家素养准则")
    assert len(re.findall(r"^\d+\. ", text, re.M)) == 7
    for phrase in ("已证实", "待核实", "推演", "一到三件"):
        assert phrase in text
    for phrase in ("团队能力", "六项"):
        assert phrase not in text
