"""纯领域的公司名称、简称以及原文位置候选。"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from server.contexts.memory.people.models import PeopleState

_SUFFIX = re.compile(r"(?:科技|信息技术)?(?:股份有限|有限责任|有限|集团)?公司$")


def find_company_mentions(state: PeopleState, text: str, *, limit: int) -> list[dict[str, Any]]:
    """匹配显式名称、已有别名及常见企业后缀，保留可能的同名档案。"""
    matches: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for record in state.orgs.values():
        if record["trashed_at"] is not None or record["merged_into_id"] is not None:
            continue
        for span in _company_spans(record, text):
            if any(row["id"] == record["id"] for row in matches[span]):
                continue
            profile = record["profile"]
            matches[span].append({
                "id": record["id"], "label": record["name"],
                "detail": " · ".join(filter(None, (profile.get("industry"), profile.get("city")))),
                "background": profile.get("summary", "")[:220],
            })
    return [
        {"kind": "organization", "start": start, "end": end, "text": text[start:end], "candidates": rows[:12]}
        for (start, end), rows in sorted(matches.items(), key=lambda pair: (pair[0][0], -pair[0][1]))[:limit]
    ]


def _company_spans(record: dict[str, Any], text: str) -> set[tuple[int, int]]:
    """只在有名称证据时提出候选，短简称由主人确认。"""
    name = record["name"]
    short = _SUFFIX.sub("", name)
    aliases = [name, *record["profile"].get("aliases", [])]
    if short != name and len(short) >= 2:
        aliases.extend([short, short + "公司"])
    labels = sorted({alias for alias in aliases if len(alias.strip()) >= 2}, key=len, reverse=True)
    if not labels:
        return set()
    pattern = re.compile("|".join(re.escape(label) for label in labels), re.IGNORECASE)
    return {match.span() for match in pattern.finditer(text)}
