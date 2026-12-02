"""头几天：按顺序问几个了解主人的问题，每个只问一次。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

QUESTIONS: tuple[tuple[str, str], ...] = (
    ("work", "你平时主要做什么？"),
    ("busy", "最近在忙什么？"),
    ("people", "哪几位是你这阵子最要紧的人？"),
    ("outward", "以后替你对外说话，用你的名义还是「你的管家」？"),
    ("connect", "要不要连上日历和通讯录？在「更多」里就能连。"),
)


def in_window(started_at: datetime | None, now: datetime, *, days: int) -> bool:
    """头几天窗口：开始过，且距今不超过 days 天。"""
    return started_at is not None and now - started_at <= timedelta(days=days)


def next_question(
    asked: Collection[str], *, outward_asked: bool
) -> tuple[str, str] | None:
    """取第一个没问过的问题；对外名义已问过就跳过。"""
    for key, text in QUESTIONS:
        if key in asked or (key == "outward" and outward_asked):
            continue
        return key, text
    return None
