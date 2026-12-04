"""调研派工（带联网工具的）交付的代码验收（N7 设计稿第 5.2 节；契约稿第 9.2 节）。

- 报告必有三节「结论」「发现」「出处」（派工没给 ``required_sections`` 时由这里补上）；
- 交付清单里恰有一份 ``json`` 成果，名字恰为 ``findings.json``，过严格模型与来源账本的核对；
- 报告「出处」一节里的每个网址都必须在来源账本里。
不符就按第一版的规矩退回重做一次。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from server.contexts.workshop.application.sections import section_lines
from server.contexts.workshop.domain.findings import FINDINGS_NAME, check_findings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from server.contexts.workshop.application.acceptance import Delivered

REPORT_SECTIONS = ("结论", "发现", "出处")
"""调研报告缺省必有的三节。"""

_URL = re.compile(r"https?://[^\s<>\"'）)\]」』，。；、]+")
_REPORT_KINDS = ("md", "html", "docx")


def research_sections(required: tuple[str, ...]) -> tuple[str, ...]:
    """调研派工的必有章节：派工给了就用派工的，没给用三节。"""
    return required or REPORT_SECTIONS


def research_problems(delivered: Sequence[Delivered],
                      sources: Mapping[str, datetime]) -> tuple[str, ...]:
    """调研交付的问题句（空表示通过）。"""
    problems: list[str] = []
    jsons = [d for d in delivered if d.kind == "json"]
    if [d.name for d in jsons] != [FINDINGS_NAME]:
        problems.append(f"要交恰好一份名为 {FINDINGS_NAME} 的 json 成果（调研成果清单）")
    for item in jsons:
        if item.name == FINDINGS_NAME:
            problems += check_findings(item.data, sources)[1]
    for item in delivered:
        if item.kind in _REPORT_KINDS:
            problems += _cited_outside(item, sources)
    return tuple(problems)


def findings_without_tools(delivered: Sequence[Delivered]) -> tuple[str, ...]:
    """没带联网工具的派工交的 ``findings.json``：账本是空的，有一条发现就不过（防编造的查证结果）。"""
    problems: list[str] = []
    for item in delivered:
        if item.kind == "json" and item.name == FINDINGS_NAME:
            problems += check_findings(item.data, {})[1]
    return tuple(problems)


def _cited_outside(item: Delivered, sources: Mapping[str, datetime]) -> list[str]:
    """报告「出处」一节里不在账本里的网址。"""
    try:
        lines = section_lines(item.kind, item.data, "出处") or []
    except ValueError:
        return [f"{item.name}：读不出「出处」一节"]
    outside = sorted({url.rstrip(".,") for line in lines for url in _URL.findall(line)}
                     - set(sources))
    return [f"{item.name} 的「出处」里有不是这次搜到或读过的网址：{url}" for url in outside[:5]]
