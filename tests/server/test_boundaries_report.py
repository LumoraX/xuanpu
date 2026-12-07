"""边界报告：合约文件与只报告脚本的形状检查（脚本本身恒退出 0，不阻断）。"""

from __future__ import annotations

import configparser
import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "ci" / "boundaries.sh"
CONFIG = REPO_ROOT / ".importlinter"

# 与规范第 10 节「边界报告」一致的五份合约名
CONTRACT_NAMES = {
    "layers": "分层：api → contexts → kernel",
    "independence": "上下文之间独立，只许经 api 与 events",
    "kernel_no_contexts": "kernel 不依赖 contexts",
    "domain_no_io": "domain 不 import IO",
    "plugins_isolated": "plugins 不依赖 contexts 与 platform",
}


def test_script_exists_and_executable() -> None:
    """脚本存在且可执行。"""
    assert SCRIPT.is_file()
    assert os.access(SCRIPT, os.X_OK)


def test_config_has_five_contracts() -> None:
    """.importlinter 恰有五份合约，名字与规范一致。"""
    parser = configparser.ConfigParser()
    parser.read(CONFIG, encoding="utf-8")
    sections = [s for s in parser.sections() if s.startswith("importlinter:contract:")]
    names = {parser[s]["name"] for s in sections}
    assert names == set(CONTRACT_NAMES.values())
    assert len(sections) == 5


def test_script_last_line_and_exit_zero() -> None:
    """脚本退出码恒为 0，最后一行是 BROKEN_CONTRACTS=n VIOLATIONS=m。"""
    env = dict(os.environ)
    # 工作树里可能没有 .venv：用当前解释器所在环境里的 lint-imports
    linter = Path(sys.executable).parent / "lint-imports"
    if linter.is_file():
        env["LINT_IMPORTS"] = str(linter)
    done = subprocess.run(
        [str(SCRIPT)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    last = done.stdout.rstrip("\n").splitlines()[-1]
    assert re.fullmatch(r"BROKEN_CONTRACTS=\d+ VIOLATIONS=\d+", last), last
    # 哨兵值说明 import-linter 没跑成，不能当作报告
    assert "VIOLATIONS=999999" not in last, done.stdout


def test_counter_classifies_edges() -> None:
    """计数脚本对几条典型边的分类与 .importlinter 的语义一致。"""
    mod = _counter()
    violated = mod.violated
    assert violated("server.kernel.x", "server.contexts.agenda.store") == [
        "layers",
        "kernel_no_contexts",
    ]
    assert violated("server.contexts.memory.a", "server.contexts.agenda.api") == []
    assert violated("server.contexts.memory.a", "server.contexts.steward.commission.events") == []
    assert violated("server.contexts.memory.a", "server.contexts.governance.compartments_api") == []
    assert violated("server.contexts.memory.a", "server.contexts.steward.learning.events") == []
    assert violated("server.contexts.memory.a", "server.contexts.evolution.api") == []
    assert violated("server.contexts.memory.a", "server.contexts.agenda.store") == ["independence"]
    assert violated("server.contexts.memory.a", "server.contexts.memory.b") == []
    assert violated("server.contexts.memory.domain.m", "httpx") == ["domain_no_io"]
    assert violated("plugins.p", "server.platform") == ["plugins_isolated"]


def _counter() -> ModuleType:
    """加载违规计数脚本为模块。"""
    spec = importlib.util.spec_from_file_location(
        "count_boundary_violations", REPO_ROOT / "scripts" / "ci" / "count_boundary_violations.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _contract(name: str) -> configparser.SectionProxy:
    """读 .importlinter 里指定键的合约段。"""
    parser = configparser.ConfigParser()
    parser.read(CONFIG, encoding="utf-8")
    return parser[f"importlinter:contract:{name}"]


def _lines(section: configparser.SectionProxy, key: str) -> list[str]:
    """把多行配置值拆成去空白的列表。"""
    return [line.strip() for line in section[key].splitlines() if line.strip()]


def test_independence_modules_match_context_dirs() -> None:
    """server/contexts 下的包集合必须等于 independence 合约的 modules（新增上下文没改合约就失败）。"""
    dirs = {
        f"server.contexts.{d.name}"
        for d in (REPO_ROOT / "server" / "contexts").iterdir()
        if d.is_dir() and (d / "__init__.py").is_file()
    }
    assert set(_lines(_contract("independence"), "modules")) == dirs
    assert {f"server.contexts.{c}" for c in _counter().CONTEXTS} == dirs


def test_counter_lists_match_importlinter() -> None:
    """计数脚本的分层与 IO 清单必须与 .importlinter 一致。"""
    mod = _counter()
    assert list(mod.LAYERS) == _lines(_contract("layers"), "layers")
    assert set(mod.IO_ROOTS) == set(_lines(_contract("domain_no_io"), "forbidden_modules"))
