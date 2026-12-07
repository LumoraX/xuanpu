"""第三版界面（U1）静态守卫：体积/行数预算、中英文键对称与 v3_ 前缀零冲突、禁词零出现、无 innerHTML 与零非注释 CJK、按需清单一致。"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from web import static_dir
from web.v1_assets import read_manifest

V1 = static_dir() / "v1"
V3_DIR = V1 / "v3"
V3_BUDGET_BYTES = 40 * 1024  # 40 KiB
V3_MAX_LINES = 450
FORBIDDEN_WORDS = ("企业", "租户", "员工")
CHECK_CJK = Path(__file__).resolve().parents[1] / "v1" / "static_check.cjs"


def _node() -> str:
    """获取本机 node 路径。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("需要 Node.js 执行静态检查")
    return node


def _locale_keys(path: Path) -> set[str]:
    """在 Node 里加载语言包文件并返回它定义的键集合。"""
    code = (
        "const fs = require('node:fs'); const vm = require('node:vm');"
        "const file = process.argv[1];"
        "const ctx = { XV1: { locales: {} }, console }; ctx.globalThis = ctx;"
        "vm.runInNewContext(fs.readFileSync(file, 'utf8'), ctx, { filename: file });"
        "const lang = Object.keys(ctx.XV1.locales)[0];"
        "console.log(JSON.stringify(Object.keys(ctx.XV1.locales[lang]).sort()));"
    )
    res = subprocess.run([_node(), "-e", code, str(path)], capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    return set(json.loads(res.stdout))


def test_v3_scripts_within_byte_and_line_budgets() -> None:
    """v3/*.js 合计未压缩 UTF-8 不超过 40 KiB，每个文件不超过 450 行；按需面板也不超过 450 行。"""
    v3_files = sorted(V3_DIR.glob("*.js"))
    assert [p.name for p in v3_files] == ["cards.js", "org-switch.js"]
    total_bytes = sum(p.stat().st_size for p in v3_files)
    assert total_bytes <= V3_BUDGET_BYTES, f"v3/*.js 合计 {total_bytes} 字节超过 {V3_BUDGET_BYTES}"
    for path in [*v3_files, V1 / "more" / "market.js", V1 / "more" / "organization.js"]:
        lines = path.read_text(encoding="utf-8").count("\n")
        assert lines <= V3_MAX_LINES, (path.name, lines)


def test_v3_locale_symmetry_prefix_and_no_clashes() -> None:
    """locales/v3.{zh,en}.js 键集合完全对称、全部以 v3_ 开头，且与既有语言包零重名。"""
    zh_keys = _locale_keys(V1 / "locales" / "v3.zh.js")
    en_keys = _locale_keys(V1 / "locales" / "v3.en.js")
    assert zh_keys == en_keys
    assert len(zh_keys) >= 100
    assert all(k.startswith("v3_") for k in zh_keys)
    for existing in ("zh.js", "v2.zh.js", "push.zh.js"):
        assert zh_keys.isdisjoint(_locale_keys(V1 / "locales" / existing)), existing


def test_v3_zh_has_no_forbidden_words() -> None:
    """locales/v3.zh.js 严禁出现「企业」「租户」「员工」。"""
    text = (V1 / "locales" / "v3.zh.js").read_text(encoding="utf-8")
    for word in FORBIDDEN_WORDS:
        assert word not in text, f"locales/v3.zh.js 不允许出现禁词：{word}"


def test_v3_files_have_no_inner_html_and_no_cjk_literals() -> None:
    """所有第三版新增脚本零 innerHTML（含注释）且去注释后零 CJK 字面量。"""
    targets = [
        V3_DIR / "org-switch.js",
        V3_DIR / "cards.js",
        V1 / "more" / "market.js",
        V1 / "more" / "organization.js",
    ]
    for path in targets:
        assert "innerHTML" not in path.read_text(encoding="utf-8"), path
    res = subprocess.run([_node(), str(CHECK_CJK), "cjk", *(str(p) for p in targets)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout) == []


def test_index_lists_v3_scripts_and_lazy_manifest() -> None:
    """index.html 按顺序加载 v3 首屏脚本且清单覆盖 more/market.js 与 more/organization.js。"""
    html = (V1 / "index.html").read_text(encoding="utf-8")
    manifest = read_manifest(html)
    assert "more/market.js" in manifest
    assert "more/organization.js" in manifest
    scripts = [m for m in re.findall(r'<script[^>]*\ssrc="/assets/v1/([^"?]+)', html)]
    for rel in ("locales/v3.zh.js", "locales/v3.en.js", "v3/org-switch.js", "v3/cards.js"):
        assert rel in scripts
        assert scripts.index(rel) > scripts.index("v2/findings.js")
        assert scripts.index(rel) < scripts.index("shell.js")
