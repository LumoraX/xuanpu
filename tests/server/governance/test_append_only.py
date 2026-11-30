"""验收 10：留痕只追加。静态检查治理上下文里谁碰了 ``governance.record`` 集合、怎么碰的。"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3] / "server" / "contexts" / "governance"
DOCUMENTS = ROOT / "adapters" / "documents.py"


def _trees() -> dict[Path, ast.Module]:
    """上下文里每个 py 文件的语法树。"""
    return {p: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(ROOT.rglob("*.py"))}


def _mentions(node: ast.AST, name: str) -> bool:
    """节点里有没有引用名字 ``name``。"""
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node))


def _functions(tree: ast.Module) -> list[ast.AsyncFunctionDef | ast.FunctionDef]:
    """文件里所有函数（含方法）。"""
    return [n for n in ast.walk(tree)
            if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef)]


def _method_calls(node: ast.AST, attr: str) -> list[ast.Call]:
    """节点里 ``.attr(...)`` 形式的调用。"""
    return [n for n in ast.walk(node) if isinstance(n, ast.Call)
            and isinstance(n.func, ast.Attribute) and n.func.attr == attr]


def test_record_collection_string_only_in_documents() -> None:
    """``"governance.record"`` 这个字符串只在 adapters/documents.py 里出现。"""
    hits = [p for p, tree in _trees().items() for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and n.value == "governance.record"]
    assert hits == [DOCUMENTS]


def test_only_three_functions_touch_records_in_documents() -> None:
    """documents.py 里引用 ``RECORDS`` 的函数恰是追加、读一行、翻页三个。"""
    tree = _trees()[DOCUMENTS]
    touching = {f.name for f in _functions(tree) if _mentions(f, "RECORDS")}
    assert touching == {"append_record", "record", "records_page"}


def test_append_record_is_create_only() -> None:
    """``append_record`` 只有一次 ``put``，且 ``expected_version`` 是常量 ``None``。"""
    tree = _trees()[DOCUMENTS]
    func = next(f for f in _functions(tree) if f.name == "append_record")
    puts = _method_calls(func, "put")
    assert len(puts) == 1
    version = next(k for k in puts[0].keywords if k.arg == "expected_version")
    assert isinstance(version.value, ast.Constant)
    assert version.value.value is None
    assert not _method_calls(func, "delete")


def test_nobody_deletes_or_rewrites_records() -> None:
    """全上下文里，凡引用 ``RECORDS`` 的函数都不调 ``delete``；``put`` 只出现在 append_record。"""
    for path, tree in _trees().items():
        for func in _functions(tree):
            if not _mentions(func, "RECORDS"):
                continue
            assert not _method_calls(func, "delete"), f"{path}:{func.name} 删了留痕"
            if func.name != "append_record":
                assert not _method_calls(func, "put"), f"{path}:{func.name} 写了留痕"


def test_other_modules_only_read_records_with_get() -> None:
    """别的模块若引用 ``RECORDS``，只能在 ``GovernanceService.records`` 里做只读的 ``get``。"""
    for path, tree in _trees().items():
        if path == DOCUMENTS:
            continue
        for func in _functions(tree):
            if not _mentions(func, "RECORDS"):
                continue
            assert (path.name, func.name) == ("governance_service.py", "records")
            assert len(_method_calls(func, "get")) == 1
            assert not _method_calls(func, "put")
            assert not _method_calls(func, "delete")
