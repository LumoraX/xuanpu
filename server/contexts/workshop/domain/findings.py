"""调研成果 ``findings.json`` 的严格模型与代码验收（契约稿第 9.2 节冻结；N7 产、N4 读）。

形状变了要升 ``version``；读的一方遇到别的版本当作没有这份成果。验收只看这件派工的来源账本
（网址 → 被搜到或被读的时间）：网址必须在账本里、主机名与网址一致、时间差不超过 1 秒。
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, Literal
from urllib.parse import urlsplit

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

FINDINGS_NAME = "findings.json"
"""调研成果的文件名（成果名字恰为它）。"""

TIME_SLACK = timedelta(seconds=1)
"""``fetched_at`` 与账本时间至多差多少。"""

_Line = Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Finding(BaseModel):
    """一条发现：一句话、出处网址与读到的时间。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    statement: _Line
    value_key: Annotated[str, StringConstraints(min_length=1, max_length=40)] | None
    url: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    host: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    title: Annotated[str, StringConstraints(max_length=80)]
    fetched_at: AwareDatetime
    trust: Literal["external"]


class Findings(BaseModel):
    """``findings.json`` 整份：问题、发现（0–50 条）、查了没查到的（0–20 条）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Literal[1]
    question: _Line
    findings: tuple[Finding, ...] = Field(max_length=50)
    not_found: tuple[_Line, ...] = Field(max_length=20)


def parse_findings(raw: bytes) -> Findings:
    """严格解析；不合法抛 ``ValueError``（含 pydantic 的 ``ValidationError``）。"""
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("findings.json 不是 UTF-8 的 JSON") from exc
    return Findings.model_validate(value)


def _finding_problem(index: int, item: Finding, ledger: Mapping[str, datetime]) -> str | None:
    """一条发现对账本的问题；没有交回 ``None``。"""
    seen = ledger.get(item.url)
    if seen is None:
        return f"findings.json 第 {index} 条的网址不是这次搜到或读过的"
    if item.host != (urlsplit(item.url).hostname or ""):
        return f"findings.json 第 {index} 条的 host 与网址的主机名不一致"
    if abs(item.fetched_at - seen) > TIME_SLACK:
        return f"findings.json 第 {index} 条的 fetched_at 与实际读到的时间对不上"
    return None


def check_findings(raw: bytes, ledger: Mapping[str, datetime]) -> tuple[
        Findings | None, tuple[str, ...]]:
    """验收：交回解析结果与问题句（空表示通过）；解析不了交回 ``None`` 与一条问题。"""
    try:
        parsed = parse_findings(raw)
    except ValidationError as exc:
        where = "、".join(".".join(map(str, e["loc"])) for e in exc.errors()[:3])
        return None, (f"findings.json 字段不合格：{where}",)
    except ValueError as exc:
        return None, (str(exc),)
    problems = [p for i, item in enumerate(parsed.findings, 1)
                if (p := _finding_problem(i, item, ledger)) is not None]
    return parsed, tuple(problems)
