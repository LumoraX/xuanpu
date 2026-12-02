"""交付清单解析与验收检查的测试。"""

from __future__ import annotations

import io
import json

import pytest
from docx import Document
from openpyxl import Workbook

from server.contexts.workshop.application.acceptance import check, parse_manifest
from server.contexts.workshop.domain.kinds import DeliveryManifest
from server.kernel.errors import InvalidRequestError


def manifest(*entries: tuple[str, str]) -> DeliveryManifest:
    """按 (路径, 种类) 造清单。"""
    return DeliveryManifest.model_validate(
        {"artifacts": [{"path": p, "name": p.split("/")[-1], "kind": k} for p, k in entries]}
    )


def docx_bytes(*headings: str) -> bytes:
    """现造 docx。"""
    doc = Document()
    for h in headings:
        doc.add_heading(h, level=1)
        doc.add_paragraph("正文")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def xlsx_bytes(cells: dict[str, object] | None) -> bytes:
    """现造 xlsx；None 表示空表。"""
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    for ref, val in (cells or {}).items():
        ws[ref] = val
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def run(m: DeliveryManifest, files: dict[str, bytes], expected: tuple[str, ...], sections: tuple[str, ...] = ()):  # type: ignore[no-untyped-def]
    """调 check。"""
    return check(m, files, expected=expected, required_sections=sections, max_bytes=1_000_000)


def test_manifest_rejects_traversal_and_duplicates() -> None:
    """路径穿越、绝对路径、重复、未知种类都拒。"""
    def raw(arts: list[dict[str, str]]) -> bytes:
        return json.dumps({"artifacts": arts}).encode()

    good = {"path": "outputs/a.md", "name": "a", "kind": "md"}
    assert parse_manifest(raw([good])).artifacts[0].kind == "md"
    for bad in (
        [{**good, "path": "outputs/../x"}],
        [{**good, "path": "/etc/x"}],
        [{**good, "path": "outputs//x"}],
        [good, good],
        [{**good, "kind": "exe"}],
        [],
    ):
        with pytest.raises(InvalidRequestError):
            parse_manifest(raw(bad))
    with pytest.raises(InvalidRequestError):
        parse_manifest(b'{"artifacts": [], "artifacts": []}')
    with pytest.raises(InvalidRequestError):
        parse_manifest(raw([good]).replace(b"}]}", b',"x":1}]}'))


def test_missing_expected_kind_fails() -> None:
    """缺期望种类、清单文件不在 files 里都不过。"""
    m = manifest(("outputs/a.md", "md"))
    rep, got = run(m, {"outputs/a.md": b"# hi"}, ("xlsx",))
    assert not rep.passed and "缺少成果：xlsx" in rep.problems
    rep, _ = run(m, {}, ("md",))
    assert not rep.passed
    rep, got = run(m, {"outputs/a.md": b"# hi"}, ("md",))
    assert rep.passed and got[0].kind == "md" and got[0].data == b"# hi"


def test_fake_docx_fails_format() -> None:
    """扩展名 docx、内容是纯文本，格式不过，且不再查章节。"""
    m = manifest(("outputs/a.docx", "docx"))
    rep, _ = run(m, {"outputs/a.docx": b"just text"}, ("docx",), ("摘要",))
    assert not rep.passed
    assert not any("缺少章节" in p for p in rep.problems)


def test_oversize_fails() -> None:
    """超大小上限不过。"""
    m = manifest(("outputs/a.md", "md"))
    rep, _ = check(m, {"outputs/a.md": b"x" * 20}, expected=("md",), required_sections=(), max_bytes=10)
    assert not rep.passed


def test_required_sections_in_docx_md_html() -> None:
    """章节在 docx、md、html 里都要找得到。"""
    m = manifest(("outputs/a.docx", "docx"))
    rep, _ = run(m, {"outputs/a.docx": docx_bytes("摘要", "结论")}, ("docx",), ("摘要", "结论"))
    assert rep.passed, rep.problems
    rep, _ = run(m, {"outputs/a.docx": docx_bytes("摘要")}, ("docx",), ("摘要", "结论"))
    assert not rep.passed and "缺少章节「结论」" in rep.problems

    m = manifest(("outputs/a.md", "md"))
    rep, _ = run(m, {"outputs/a.md": "## 摘要\n正文\n#  结 论 \n".encode()}, ("md",), ("摘要", "结论"))
    assert rep.passed, rep.problems
    rep, _ = run(m, {"outputs/a.md": "## 摘要\n".encode()}, ("md",), ("结论",))
    assert "缺少章节「结论」" in rep.problems

    m = manifest(("outputs/a.html", "html"))
    html = "<html><body><h2>摘要</h2><h3> <b>结论</b> </h3></body></html>".encode()
    rep, _ = run(m, {"outputs/a.html": html}, ("html",), ("摘要", "结论"))
    assert rep.passed, rep.problems
    rep, _ = run(m, {"outputs/a.html": b"<h1>x</h1>\x00"}, ("html",), ("x",))
    assert not rep.passed


def test_xlsx_empty_sheet_or_error_formula_fails() -> None:
    """空表、错误值、错误公式都不过；好表过。"""
    m = manifest(("outputs/a.xlsx", "xlsx"))
    rep, _ = run(m, {"outputs/a.xlsx": xlsx_bytes({"A1": 1, "B1": "=A1*2"})}, ("xlsx",))
    assert rep.passed, rep.problems
    rep, _ = run(m, {"outputs/a.xlsx": xlsx_bytes(None)}, ("xlsx",))
    assert not rep.passed
    rep, _ = run(m, {"outputs/a.xlsx": xlsx_bytes({"A1": 1, "B1": "=A1/0", "C1": "=#REF!+1"})}, ("xlsx",))
    assert not rep.passed and any("#REF!" in p for p in rep.problems)
    rep, _ = run(m, {"outputs/a.xlsx": xlsx_bytes({"A1": "#DIV/0!"})}, ("xlsx",))
    assert not rep.passed


def test_png_magic() -> None:
    """png 查头 8 字节。"""
    m = manifest(("outputs/a.png", "png"))
    rep, _ = run(m, {"outputs/a.png": b"\x89PNG\r\n\x1a\n" + b"0" * 4}, ("png",))
    assert rep.passed
    rep, _ = run(m, {"outputs/a.png": b"GIF89a....."}, ("png",))
    assert not rep.passed


def test_required_sections_without_readable_document_fails() -> None:
    """要求章节但没有可读文档：只交 xlsx 时逐个报缺；文档损坏时报一条无法核对。"""
    m = manifest(("outputs/a.xlsx", "xlsx"))
    rep, _ = run(m, {"outputs/a.xlsx": xlsx_bytes({"A1": 1})}, ("xlsx",), ("摘要",))
    assert not rep.passed and "缺少章节「摘要」" in rep.problems

    m = manifest(("outputs/a.docx", "docx"))
    rep, _ = run(m, {"outputs/a.docx": b"just text"}, ("docx",), ("摘要", "结论"))
    assert not rep.passed
    assert "没有交付可读的文档，无法核对章节" in rep.problems
    assert not any("缺少章节" in p for p in rep.problems)
