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
