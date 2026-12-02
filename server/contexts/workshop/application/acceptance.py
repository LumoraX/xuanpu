"""匠人交付的确定性验收：清单、格式、内容三条，不调模型。标签不在这里算。"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import TYPE_CHECKING

from pydantic import ValidationError

from server.contexts.workshop.domain.kinds import KIND_CONTENT_TYPES, DeliveryManifest
from server.contexts.workshop.work_tasks.artifact_rules import json_value
from server.contexts.workshop.work_tasks.formats import validate_content
from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from collections.abc import Mapping

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_XLSX_ERRORS = ("#REF!", "#DIV/0!", "#NAME?", "#VALUE!", "#N/A", "#NUM!", "#NULL!")
_SECTION_KINDS = ("docx", "md", "html")


@dataclass(frozen=True)
class Delivered:
    """一份通过验收的交付文件。"""

    path: str
    name: str
    kind: str
    data: bytes


@dataclass(frozen=True)
class AcceptanceReport:
    """验收结论；problems 是给匠人当重做说明的中文句子。"""

    passed: bool
    problems: tuple[str, ...]


def parse_manifest(raw: bytes) -> DeliveryManifest:
    """严格解析交付清单；任何不合法都抛 InvalidRequestError。"""
    parsed = json_value(raw)
    try:
        return DeliveryManifest.model_validate(parsed)
    except ValidationError as exc:
        raise InvalidRequestError("交付清单字段无效") from exc


def _squash(text: str) -> str:
    """去掉全部空白，用于标题比对。"""
    return re.sub(r"\s+", "", text)


class _Headings(HTMLParser):
    """收集 h1 到 h6 的文字。"""

    def __init__(self) -> None:
        """初始化。"""
        super().__init__()
        self.found: list[str] = []
        self._depth = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """进入标题。"""
        if re.fullmatch(r"h[1-6]", tag):
            self._depth += 1
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        """离开标题，记下文字。"""
        if re.fullmatch(r"h[1-6]", tag) and self._depth:
            self._depth -= 1
            self.found.append(_squash("".join(self._buf)))

    def handle_data(self, data: str) -> None:
        """标题内的文字。"""
        if self._depth:
            self._buf.append(data)


def _check_format(kind: str, data: bytes, max_bytes: int) -> str | None:
    """格式检查；返回一句问题或 None。"""
    if len(data) > max_bytes:
        return f"{kind} 文件太大，超过了 {max_bytes} 字节"
    if kind == "png":
        return None if data.startswith(_PNG_MAGIC) else "png 文件不是真正的 PNG 图片"
    if kind == "html":
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return "html 文件不是 UTF-8 编码"
        return "html 文件含有二进制内容" if "\x00" in text else None
    try:
        validate_content(data, KIND_CONTENT_TYPES[kind])
    except InvalidRequestError as exc:
        return f"{kind} 文件格式不对：{exc.message}"
    return None


def _headings(kind: str, data: bytes) -> list[str]:
    """取文档里的标题（已去空白）。"""
    if kind == "docx":
        from docx import Document

        return [_squash(p.text) for p in Document(io.BytesIO(data)).paragraphs]
    text = data.decode("utf-8-sig" if kind == "md" else "utf-8")
    if kind == "md":
        return [_squash(line.lstrip().lstrip("#")) for line in text.splitlines()]
    parser = _Headings()
    parser.feed(text)
    return parser.found


def _headings_safe(kind: str, data: bytes) -> tuple[set[str], str | None]:
    """取标题集合；读不出时返回一句问题。"""
    try:
        return set(_headings(kind, data)), None
    except Exception as exc:  # 解析库抛的类型不一，统一落成一句话问题，不吞
        return set(), f"{kind} 文件读不出内容：{type(exc).__name__}"


def _check_xlsx(name: str, data: bytes) -> list[str]:
    """工作表非空、没有错误值或错误公式。"""
    from openpyxl import load_workbook  # type: ignore[import-untyped]  # 该库无类型桩

    try:
        book = load_workbook(io.BytesIO(data))
    except Exception as exc:  # 解析库抛的类型不一，统一落成一句话问题，不吞
        return [f"{name} 打不开：{type(exc).__name__}"]
    problems: list[str] = []
    for sheet in book.worksheets:
        values = [c for row in sheet.iter_rows() for c in row if c.value is not None]
        if not values:
            problems.append(f"{name} 的工作表「{sheet.title}」是空的")
        for cell in values:
            text = str(cell.value)
            bad = next((e for e in _XLSX_ERRORS if e in text), None)
            if cell.data_type == "e" or bad:
                problems.append(f"{name} 的 {sheet.title}!{cell.coordinate} 有错误值{bad or text}")
    return problems


def check(
    manifest: DeliveryManifest,
    files: Mapping[str, bytes],
    *,
    expected: tuple[str, ...],
    required_sections: tuple[str, ...],
    max_bytes: int,
) -> tuple[AcceptanceReport, tuple[Delivered, ...]]:
    """对交付做清单、格式、内容三条验收；返回结论与通过格式检查的文件。"""
    problems: list[str] = []
    kinds = {e.kind for e in manifest.artifacts}
    problems += [f"缺少成果：{k}" for k in expected if k not in kinds]
    delivered: list[Delivered] = []
    found: set[str] = set()
    docs_read = 0
    docs_listed = sum(1 for e in manifest.artifacts if e.kind in _SECTION_KINDS)
    for entry in manifest.artifacts:
        data = files.get(entry.path)
        if data is None:
            problems.append(f"清单里的文件 {entry.path} 没有交上来")
            continue
        bad = _check_format(entry.kind, data, max_bytes)
        if bad:
            problems.append(f"{entry.name}：{bad}")
            continue  # 格式不过就不再查内容
        if entry.kind in _SECTION_KINDS:
            heads, bad = _headings_safe(entry.kind, data)
            if bad:
                problems.append(f"{entry.name}：{bad}")
                continue
            found |= heads
            docs_read += 1
        elif entry.kind == "xlsx":
            problems += _check_xlsx(entry.name, data)
        delivered.append(Delivered(entry.path, entry.name, entry.kind, data))
    if docs_read:  # 章节在所有读得出的文档合起来里找
        problems += [f"缺少章节「{s}」" for s in required_sections if _squash(s) not in found]
    elif required_sections and docs_listed:  # 交了文档却都读不出：格式问题已说明原因，只补一条
        problems.append("没有交付可读的文档，无法核对章节")
    elif required_sections:  # 根本没交文档：每个必需章节都算缺
        problems += [f"缺少章节「{s}」" for s in required_sections]
    return AcceptanceReport(not problems, tuple(problems)), tuple(delivered)
