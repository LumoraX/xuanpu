"""参与人判定：把文字切成参与人，认出哪些是主人自己。

主人可能以「我」、自己的邮箱或显示名出现在参与人里（大小写、首尾空白不同），这些都不算别人；
只有别人在场时才走「不动别人」那条路（只建占位日程并拟邀请草稿）。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

OWNER_WORDS = frozenset({"我", "me", "myself", "self"})
"""指主人自己的词（比较时不分大小写）。"""

_SEPARATORS = re.compile(r"[,，;；\n]")
"""参与人文字的分隔符：中英文逗号、分号与换行。"""


def split_attendees(text: str) -> tuple[str, ...]:
    """按逗号、分号、换行切开参与人文字；去首尾空白、去空项，保序去重。"""
    seen: dict[str, None] = {}
    for part in _SEPARATORS.split(text):
        name = part.strip()
        if name:
            seen.setdefault(name, None)
    return tuple(seen)


def _owner_keys(email: str | None, display_name: str) -> frozenset[str]:
    """主人自己的各种叫法，统一成去空白、不分大小写的形式。"""
    keys = {word.casefold() for word in OWNER_WORDS}
    for alias in (email, display_name):
        if alias is not None and alias.strip():
            keys.add(alias.strip().casefold())
    return frozenset(keys)


def others(attendees: Iterable[str], *, email: str | None,
           display_name: str) -> tuple[str, ...]:
    """参与人里除主人自己以外的那些（去首尾空白、去空项，保持原顺序）。"""
    keys = _owner_keys(email, display_name)
    result: list[str] = []
    for attendee in attendees:
        name = attendee.strip()
        if name and name.casefold() not in keys:
            result.append(name)
    return tuple(result)


__all__ = ["OWNER_WORDS", "others", "split_attendees"]
