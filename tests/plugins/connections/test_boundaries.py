"""插件包的边界检查：只许 import 登记过的前缀；不碰子进程、环境变量与密钥库。"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PLUGINS = ROOT / "plugins" / "connections"
ALLOWED_PREFIXES = (
    "plugins.connections",
    "httpx",
    "server.kernel.connectors.sources",
    "server.kernel.connectors.outbound",
    "server.kernel.scope",
    "server.kernel.errors",
    "server.kernel.models.ports",
    # 第 3 波 N7 读网页（plugins/connections/web）：读网页端口、过闸请求类型，httpx 的底层 httpcore
    # （连接时的地址钩子）、anyio（限时与工作线程），正文抽取 trafilatura 与它带来的 lxml
    "server.kernel.connectors.web",
    "server.kernel.gate.ports",
    "httpcore",
    "anyio",
    "trafilatura",
    "lxml",
)
FORBIDDEN_TEXT = ("subprocess", "os.getenv", "os.environ", "environ[", "SecretVault")


def _files() -> list[Path]:
    """插件包里全部 Python 文件。"""
    return sorted(PLUGINS.rglob("*.py"))


def _imports(tree: ast.AST) -> list[tuple[str, int]]:
    """全部 import 的模块名（含函数内、``TYPE_CHECKING`` 里的）与行号。"""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"不许相对导入：第 {node.lineno} 行"
            found.append((node.module or "", node.lineno))
            if node.module == "os":
                names = {a.name for a in node.names}
                assert not names & {"getenv", "environ"}, f"不许读环境变量：第 {node.lineno} 行"
    return found


def _allowed(module: str) -> bool:
    """模块名是否落在许可的前缀里（整段匹配）。"""
    if module.split(".")[0] in sys.stdlib_module_names:
        return True
    return any(module == p or module.startswith(p + ".") for p in ALLOWED_PREFIXES)


def test_plugin_imports_only_allowed_prefixes() -> None:
    """插件包的 import 只许标准库、httpx 与登记的纯类型模块。"""
    assert _files(), "插件包里没有文件，检查路径"
    bad = [f"{path.relative_to(ROOT)}:{line} import {module}"
           for path in _files()
           for module, line in _imports(ast.parse(path.read_text(encoding="utf-8")))
           if not _allowed(module)]
    assert bad == []


def test_plugin_has_no_subprocess_getenv_or_vault() -> None:
    """插件包里没有 subprocess、os.getenv、SecretVault 字样。"""
    bad = [f"{path.relative_to(ROOT)} 含 {word}"
           for path in _files()
           for word in FORBIDDEN_TEXT
           if word in path.read_text(encoding="utf-8")]
    assert bad == []
