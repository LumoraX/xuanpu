"""搜索词清洗：主人没提过的人名不随查询出网。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Collection


def scrub_query(query: str, *, owner_text: str, known_people: Collection[str]) -> str:
    """删掉出现在查询里、却没出现在主人原话里的已知人名，压空白；删空返回空串。"""
    cleaned = query
    # 先删长名，避免短名是长名子串时留下残片
    for name in sorted(known_people, key=len, reverse=True):
        if name and name in cleaned and name not in owner_text:
            cleaned = cleaned.replace(name, " ")
    return " ".join(cleaned.split())
