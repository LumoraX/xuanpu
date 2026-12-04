"""第二版界面的体积与行数门槛（N8 稿第 4、5.1 节）：四个卡片模块合计不超过 60 KB，新 JS 不超过 500 行，cards.js 不超过 450 行。"""

from __future__ import annotations

from pathlib import Path

V1 = Path(__file__).resolve().parents[3] / "web" / "static" / "v1"
# 卡片模块：拟稿、授权、查证会诊与它们共用的面板机制（live.js、waiting.js 是底座，另算）
CARD_MODULES = ("outbound.js", "grants.js", "findings.js", "panel.js")
# 稿第 4 节写「合计 ≤ 60 KB」，口径取 60 KiB = 60 × 1024 = 61440 字节（未压缩、UTF-8 源文件字节数）
BUDGET_BYTES = 61_440


def test_card_modules_within_budget() -> None:
    """四个卡片模块的字节数合计不超过 60 KiB（61440 字节）。"""
    sizes = {name: (V1 / "v2" / name).stat().st_size for name in CARD_MODULES}
    assert sum(sizes.values()) <= BUDGET_BYTES, sizes


def test_new_scripts_within_line_limits() -> None:
    """v2/ 下每个 JS 不超过 500 行；cards.js 不超过 450 行。"""
    for path in sorted((V1 / "v2").glob("*.js")):
        lines = path.read_text(encoding="utf-8").count("\n")
        assert lines <= 500, (path.name, lines)
    assert (V1 / "cards.js").read_text(encoding="utf-8").count("\n") <= 450
