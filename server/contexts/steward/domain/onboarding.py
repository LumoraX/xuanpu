"""头几天：需要了解主人的基础主题清单与窗口规则（由管家心跳巡检、模型自主选时机发问）。"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection

ONBOARDING_MSG_PREFIX = "msg_ob_"
"""头几天基础问询消息的 id 前缀（供下一轮识别 ONBOARDING，无需强求模型照抄固定句式）。"""

QUESTIONS: tuple[tuple[str, str], ...] = (
    ("work", "你平时主要做什么？"),
    ("busy", "最近在忙什么？"),
    ("people", "哪几位是你这阵子最要紧的人？"),
    ("outward", "以后替你对外说话，用你的名义还是「你的管家」？"),
    ("connect", "要不要连上日历和通讯录？在「更多」里就能连。"),
)

TOPIC_GOALS: dict[str, str] = {
    "work": "了解主人平时的主要工作或角色，方便贴合其工作节奏整理事项",
    "busy": "了解主人近期最核心的在忙事项，方便后续判断优先级",
    "people": "了解主人这阵子最常打交道的关键联系人或合作方，方便人脉建档",
    "outward": "确认以后替主人对外沟通时，使用主人名义还是「你的管家」名义",
    "connect": "提醒主人可以在「更多」里连接日历和通讯录，方便自动同步日程和联系人",
}


def remaining_questions(
    asked: Collection[str], *, outward_asked: bool
) -> list[tuple[str, str, str]]:
    """还没问过的主题列表：（key, 参考问题, 目的说明）；对外名义已问过就跳过。"""
    out: list[tuple[str, str, str]] = []
    for key, text in QUESTIONS:
        if key in asked or (key == "outward" and outward_asked):
            continue
        out.append((key, text, TOPIC_GOALS[key]))
    return out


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
