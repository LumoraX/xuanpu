"""抽正文（设计稿第 5.4 节第 6 步）：trafilatura 取正文与标题、lxml 取链接；不执行任何脚本。

抽取是 CPU 活，在工作线程里跑（``anyio.to_thread.run_sync``），全进程至多 2 个同时跑
（``CapacityLimiter(2)``，懒建：模块导入时可能还没有事件循环）。页面已在收的时候封顶 2 MB。
抽取算在读网页的总时限里：被取消（超时）时 ``abandon_on_cancel=True`` 不等线程跑完，调用方立刻拿到
取消；被弃置的线程跑完自行结束，期间它占的并发名额已还回去（anyio 的行为），上限只管还在等的抽取。

本模块只交回抽到的东西（``Page``）；「正文不足 200 字」怎么判在 ``judge_text``，读网页器调它。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin, urlsplit

import anyio
import lxml.etree  # type: ignore[import-untyped]  # 该库无类型桩
import lxml.html  # type: ignore[import-untyped]  # 该库无类型桩
import trafilatura

from server.kernel.connectors.web import WebReadRefused

MAX_LINKS = 50
"""一页至多交回多少条链接。"""

MIN_HTML_CHARS = 200
"""网页（html）正文至少多少字才算读到；``text/plain`` 不设这个门槛，只要非空。"""

_SCRIPT = re.compile(rb"<script\b.*?(?:</script\s*>|\Z)", re.IGNORECASE | re.DOTALL)
"""一个 ``<script>`` 元素（含标签；没闭合的算到页尾）。"""

_limiter: anyio.CapacityLimiter | None = None


def _capacity() -> anyio.CapacityLimiter:
    """全进程共用的抽取并发上限（2）。"""
    global _limiter
    if _limiter is None:
        _limiter = anyio.CapacityLimiter(2)
    return _limiter


@dataclass(frozen=True)
class Page:
    """抽出来的一页。

    Attributes:
        title: 标题；没有为空串。
        text: 正文（已去首尾空白）。
        links: 页面里 ``<a href>`` 的链接：按页面网址绝对化、只留 http(s)、去掉片段、去重保序、至多 50 条。
        script_heavy: ``<script>`` 的字节占页面一半以上。
    """

    title: str
    text: str
    links: tuple[str, ...]
    script_heavy: bool


async def extract_page(html: str, base_url: str) -> Page:
    """在工作线程里抽一页 html；页面坏到 lxml 都解析不了 → ``not_text``。"""
    return await anyio.to_thread.run_sync(_extract_sync, html, base_url,
                                          abandon_on_cancel=True, limiter=_capacity())


def plain_page(text: str) -> Page:
    """``text/plain`` 的回应直接当正文：没有标题、没有链接。"""
    return Page(title="", text=text.strip(), links=(), script_heavy=False)


def judge_text(page: Page, *, html: bool) -> None:
    """正文够不够：html 不足 200 字时脚本占一半以上 → ``needs_script``，其余 → ``not_text``；
    纯文本只要求非空。"""
    if not html:
        if not page.text:
            raise WebReadRefused("not_text", message="网页没有正文")
        return
    if len(page.text) < MIN_HTML_CHARS:
        if page.script_heavy:
            raise WebReadRefused("needs_script", message="网页要跑脚本才有正文")
        raise WebReadRefused("not_text", message="网页里抽不出正文")


def _extract_sync(html: str, base_url: str) -> Page:
    """同步抽取（在工作线程里跑）。"""
    raw = html.encode("utf-8")
    if not html.strip():
        raise WebReadRefused("not_text", message="网页是空的")
    try:
        tree = lxml.html.document_fromstring(raw, parser=lxml.html.HTMLParser(encoding="utf-8"))
    except (lxml.etree.ParserError, ValueError) as exc:
        raise WebReadRefused("not_text", message="网页解析不了") from exc
    text = trafilatura.extract(html, output_format="txt", favor_precision=True,
                               include_links=False) or ""
    meta = trafilatura.extract_metadata(html)
    title = (meta.title or "").strip() if meta is not None else ""
    script_bytes = sum(len(m.group(0)) for m in _SCRIPT.finditer(raw))
    return Page(title=title, text=text.strip(), links=_links(tree, base_url),
                script_heavy=script_bytes * 2 > len(raw))


def _links(tree: lxml.html.HtmlElement, base_url: str) -> tuple[str, ...]:
    """取 ``<a href>``：绝对化、只留 http(s)、去片段、去重保序、至多 ``MAX_LINKS`` 条。"""
    found: dict[str, None] = {}
    for element, attribute, link, _pos in tree.iterlinks():
        if element.tag != "a" or attribute != "href":
            continue
        try:
            absolute, _fragment = urldefrag(urljoin(base_url, link.strip()))
            scheme = urlsplit(absolute).scheme.casefold()
        except ValueError:
            continue  # 写坏的链接不是这页的链接，跳过；读网页本身不受影响
        if scheme in ("http", "https"):
            found.setdefault(absolute, None)
            if len(found) >= MAX_LINKS:
                break
    return tuple(found)
