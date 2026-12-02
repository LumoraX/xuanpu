"""静态检查（设计稿第 6 节验收 9）：``evals/`` 不读数据库、不读环境变量；``signals.py`` 不碰载荷。"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

EVALS = Path(__file__).resolve().parents[2] / "evals"
SOURCES = sorted(EVALS.rglob("*.py"))
DB_MODULES = ("asyncpg", "aiosqlite", "sqlite3", "psycopg", "psycopg2",
              "server.kernel.storage.postgres", "server.kernel.storage.sqlite")


def _tree(path: Path) -> ast.Module:
    """解析一个源文件。"""
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _imported(tree: ast.Module) -> list[str]:
    """文件里 import 到的全部模块名（含 from 导入的模块）。"""
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            names.append(node.module)
            names += [f"{node.module}.{alias.name}" for alias in node.names]
    return names


def test_sources_found() -> None:
    """确实扫到了 evals 的源文件（防止路径写错时全部空过）。"""
    assert any(p.name == "scenario.py" for p in SOURCES)


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(EVALS)))
def test_no_environ_in_evals(path: Path) -> None:
    """不读环境变量：没有 ``os.environ``、``os.getenv``，也不从 os 导入它们。"""
    for node in ast.walk(_tree(path)):
        if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv", "environb"):
            pytest.fail(f"{path}:{node.lineno} 读了环境变量（os.{node.attr}）")
        if isinstance(node, ast.ImportFrom) and node.module == "os":
            bad = {a.name for a in node.names} & {"environ", "getenv", "environb"}
            assert not bad, f"{path}:{node.lineno} 从 os 导入了 {bad}"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(EVALS)))
def test_no_db_drivers_in_evals(path: Path) -> None:
    """不直接 import 数据库驱动或存储的数据库实现：评测器没有读生产库的代码路径。"""
    for name in _imported(_tree(path)):
        assert not any(name == m or name.startswith(m + ".") for m in DB_MODULES), \
            f"{path} import 了 {name}"


def test_signals_never_touch_payload() -> None:
    """``signals.py`` 里不出现 payload：没有这个名字、属性、下标或字符串。"""
    tree = _tree(EVALS / "signals.py")
    for node in ast.walk(tree):
        hit = (isinstance(node, ast.Name) and node.id == "payload") \
            or (isinstance(node, ast.Attribute) and node.attr == "payload") \
            or (isinstance(node, ast.Constant) and node.value == "payload") \
            or (isinstance(node, ast.arg) and node.arg == "payload")
        assert not hit, f"signals.py:{getattr(node, 'lineno', '?')} 碰了 payload"
