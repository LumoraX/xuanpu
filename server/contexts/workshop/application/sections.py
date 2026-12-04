"""从 md、html、docx 成果里按标题取一节的正文（沿用 ``acceptance.py`` 读标题的办法扩成读段落）。

一节是标题之后、下一个标题之前的段落；标题按去掉空白后相等来认。md 的标题是 ``#`` 开头的行；
html 是 ``h1``–``h6``；docx 是样式名以 ``Heading``/``标题`` 开头的段落，或整段文字恰为标题的段落。
"""

from __future__ import annotations

import io
import re
from html.parser import HTMLParser

_SPACE = re.compile(r"\s+")
_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s*(.*?)\s*#*\s*$")


def squash(text: str) -> str:
    """去掉全部空白，用于标题比对。"""
    return _SPACE.sub("", text)


def blocks(kind: str, data: bytes) -> list[tuple[bool, str]]:
    """文档按顺序拆成（是不是标题, 文字）。读不出抛 ``ValueError``。"""
    if kind == "md":
        return _md_blocks(data.decode("utf-8-sig"))
    if kind == "html":
        parser = _Blocks()
        parser.feed(data.decode("utf-8"))
        parser.close()
        return parser.found
    if kind == "docx":
        return _docx_blocks(data)
    raise ValueError(f"{kind} 没有章节")


def _md_blocks(text: str) -> list[tuple[bool, str]]:
    """md：``#`` 行是标题，其余非空行是段落。"""
    out: list[tuple[bool, str]] = []
    for line in text.splitlines():
        match = _MD_HEADING.match(line)
        if match:
            out.append((True, match.group(1)))
        elif line.strip():
            out.append((False, line.strip()))
    return out


def _docx_blocks(data: bytes) -> list[tuple[bool, str]]:
    """docx：标题样式的段落是标题。"""
    from docx import Document

    out: list[tuple[bool, str]] = []
    for para in Document(io.BytesIO(data)).paragraphs:
        style = (para.style.name if para.style is not None else "") or ""
        heading = style.startswith(("Heading", "标题", "Title"))
        if para.text.strip():
            out.append((heading, para.text.strip()))
    return out


class _Blocks(HTMLParser):
    """html：``h1``–``h6`` 是标题，``p``、``li`` 等块是段落。"""

    _BLOCK = re.compile(r"h[1-6]|p|li|div|td|pre|blockquote")

    def __init__(self) -> None:
        """初始化。"""
        super().__init__()
        self.found: list[tuple[bool, str]] = []
        self._buf: list[str] = []
        self._heading = False

    def _flush(self) -> None:
        """把攒下的文字收成一块。"""
        text = " ".join("".join(self._buf).split())
        if text:
            self.found.append((self._heading, text))
        self._buf = []
        self._heading = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """块开始：先收前面的。"""
        if self._BLOCK.fullmatch(tag):
            self._flush()
            self._heading = bool(re.fullmatch(r"h[1-6]", tag))

    def handle_endtag(self, tag: str) -> None:
        """块结束。"""
        if self._BLOCK.fullmatch(tag):
            self._flush()

    def handle_data(self, data: str) -> None:
        """块里的文字。"""
        self._buf.append(data)

    def close(self) -> None:
        """收尾。"""
        super().close()
        self._flush()


def section_lines(kind: str, data: bytes, title: str) -> list[str] | None:
    """某一节的段落（按顺序）；没有这一节交回 ``None``。读不出抛 ``ValueError``。"""
    target = squash(title)
    lines: list[str] | None = None
    for is_heading, text in blocks(kind, data):
        # docx 里没套标题样式、但整段恰为标题的段落也算标题
        starts = squash(text) == target and (is_heading or kind == "docx")
        if is_heading or starts:
            if lines is not None:
                return lines
            if starts:
                lines = []
            continue
        if lines is not None:
            lines.append(text)
    return lines
