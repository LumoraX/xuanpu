"""搜索结果到观察的映射：来自外面的内容一律是外部内容，只留摘要与回链。"""

from __future__ import annotations

import json
import re
import unicodedata
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from plugins.connections._common.text import clip, join_summary
from server.kernel.connectors.sources import Observation
from server.kernel.scope import EXTERNAL_LABEL

if TYPE_CHECKING:
    from datetime import datetime

SUMMARY_LIMIT = 200
_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)


WEB_SCHEMES = frozenset({"http", "https"})
"""来源网址只收这两种协议。"""


def plain_text(text: str) -> str:
    """控制字符、格式字符（零宽、双向改向）与行段分隔符一律换成空格：模型与下游看到的只是一行字。"""
    return "".join(" " if unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") else c
                   for c in text)


def is_web_url(url: str) -> bool:
    """是不是 http(s) 网址（``javascript:``、``data:`` 之类不当来源）。"""
    return urlsplit(url).scheme.lower() in WEB_SCHEMES


def snippets_by_url(answer: str) -> dict[str, str]:
    """模型按固定形状交回的 ``{"results": [{url, title, snippet}]}``：网址 → 「标题 · 摘要」。

    整段回答（可带一层 ``` 围栏）必须恰好是这个形状；不是就交回空表——摘要只留主机名，不拿回答原文
    （不合形状说明模型没照模板办，可能照了查询里夹带的指令）。
    """
    found = _FENCE.fullmatch(answer.strip())
    text = found.group(1) if found else answer.strip()
    try:
        body = json.loads(text)
    except ValueError:
        return {}
    items = body.get("results") if isinstance(body, dict) else None
    if not isinstance(items, list):
        return {}
    out: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        parts = [item.get(k) for k in ("title", "snippet")]
        out.setdefault(item["url"],
                       join_summary(*(plain_text(p) for p in parts if isinstance(p, str))))
    return out


def observation_from_citation(source: str, url: str, snippets: dict[str, str],
                              fetched_at: datetime) -> Observation:
    """模型搜索的一条来源网址（服务商给的）：摘要是「主机 · 固定形状里同网址的标题与摘要」，没有就只是主机。"""
    host = urlsplit(url).hostname
    snippet = snippets.get(url)
    return Observation(
        source=source, external_id=url, kind="web",
        summary=join_summary(host, clip(snippet, SUMMARY_LIMIT) if snippet else None),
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
