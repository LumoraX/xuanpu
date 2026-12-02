"""搜索结果到观察的映射：来自外面的内容一律是外部内容，只留摘要与回链。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from plugins.connections._common.text import clip, join_summary
from server.kernel.connectors.sources import Observation
from server.kernel.scope import EXTERNAL_LABEL

if TYPE_CHECKING:
    from datetime import datetime

SUMMARY_LIMIT = 200
_SENTENCE = re.compile(r"^.*?[。！？.!?]", re.DOTALL)


def first_sentence(text: str) -> str:
    """回答的首句：到第一个 。！？.!? 为止（含），没有就是全文。"""
    found = _SENTENCE.match(text.strip())
    return found.group(0) if found else text.strip()


def observation_from_citation(source: str, url: str, answer: str,
                              fetched_at: datetime) -> Observation:
    """模型搜索的一条来源网址：摘要是「主机 · 回答首句」。"""
    host = urlsplit(url).hostname
    return Observation(
        source=source, external_id=url, kind="web",
        summary=join_summary(host, clip(first_sentence(answer), SUMMARY_LIMIT)),
        ref=url, fetched_at=fetched_at, label=EXTERNAL_LABEL)


def observation_from_brave(source: str, item: dict[str, object],
                           fetched_at: datetime) -> Observation | None:
    """Brave 的一条结果；没有网址的丢掉（没有回链就不是可用的来源）。"""
    url = item.get("url")
    if not isinstance(url, str) or not url:
        return None
    title = item.get("title")
    desc = item.get("description")
    return Observation(
        source=source, external_id=url, kind="web",
        summary=join_summary(title if isinstance(title, str) else None,
                             clip(desc, SUMMARY_LIMIT) if isinstance(desc, str) else None),
        ref=url, fetched_at=fetched_at, label=EXTERNAL_LABEL)
