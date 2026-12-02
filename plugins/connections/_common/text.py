"""文本整理：摘要截断与拼接。"""

from __future__ import annotations

import re

_SPACES = re.compile(r"\s+")


def clip(text: str, limit: int) -> str:
    """先把连续空白压成一个空格，再按字符截断；超出加「…」。"""
    squeezed = _SPACES.sub(" ", text).strip()
    if len(squeezed) <= limit:
        return squeezed
    return squeezed[:limit] + "…"


def join_summary(*parts: str | None) -> str:
    """去掉空的，用「 · 」连接。"""
    return " · ".join(p.strip() for p in parts if p and p.strip())


def check_patch_times(start: object, end: object, all_day: object, timezone: object) -> None:
    """改日程的时间字段要成套：改时间要同时给开始与结束；改全天或时区也要带上开始与结束。

    只给全天或时区而不给时间，对方那边没法照办，不能悄悄当没看见（主人填的字段不丢）。
    """
    if (start is None) != (end is None):
        raise ValueError("改时间要同时给开始与结束")
    if start is None and (all_day is not None or timezone is not None):
        raise ValueError("改全天或时区要同时给开始与结束")
