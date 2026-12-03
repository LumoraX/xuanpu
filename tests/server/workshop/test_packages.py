"""三位匠人包（``plugins/artisans``）的内容：过规范校验、技能照抄、不碰服务端代码。"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
import taifeng

from server.contexts.workshop.domain.kinds import DeliveryManifest
from spec import validate_package

ROOT = Path(__file__).resolve().parents[3]
ARTISANS = ROOT / "plugins" / "artisans"
EXAMPLE_SKILLS = ROOT / "examples" / "doc-analyst" / "skills"

COPIED = {
    "document": ("pdf-parse", "docx-compose", "doc-diff"),
    "sheet": ("excel-analysis", "analyze", "chart-render"),
    "report": ("markdown-publish", "docx-compose", "diagram-compose"),
}
"""每位匠人从 ``examples/doc-analyst/skills/`` 照抄的技能。"""

ADAPTED_SKILL_MD = {("sheet", "analyze")}
"""SKILL.md 改过前言的技能：原文 ``entry: true`` 且子技能列着本包没有的 ``pptx-compose``。"""


@pytest.mark.parametrize("artisan_id", sorted(COPIED))
def test_three_packages_validate(artisan_id: str) -> None:
    """三个包都过 ``spec.validate_package``：断网、可用命令、预算 30 万、不带幻灯片与界面。"""
    report = validate_package(ARTISANS / artisan_id)
    assert report.ok, report.errors
    assert report.warnings == ()
    manifest = report.manifest
    assert manifest is not None
    policy = manifest.spec.policy
    assert policy.sandbox.network is False
    assert policy.sandbox.shell is True
    assert policy.budget.max_session_tokens == 300000
    assert manifest.spec.ui is None
    assert manifest.spec.skills.entries == (f"{artisan_id}-artisan",)
    package_dir = ARTISANS / artisan_id
    assert not (package_dir / "skills" / "pptx-compose").exists()
    assert "pptx" not in (package_dir / "xuanpu.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize("artisan_id", sorted(COPIED))
def test_skills_copied_verbatim(artisan_id: str) -> None:
    """照抄的技能脚本与样例逐字节相同；SKILL.md 除登记的改写外也相同。"""
    skills = ARTISANS / artisan_id / "skills"
    for skill in COPIED[artisan_id]:
        source = EXAMPLE_SKILLS / skill
        files = [p for p in source.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        assert files
        for src in files:
            rel = src.relative_to(source)
            dst = skills / skill / rel
            assert dst.is_file(), dst
            if rel.as_posix() == "SKILL.md" and (artisan_id, skill) in ADAPTED_SKILL_MD:
                continue
            assert dst.read_bytes() == src.read_bytes(), dst


@pytest.mark.parametrize("artisan_id", sorted(COPIED))
def test_entry_skill_states_contract(artisan_id: str) -> None:
    """入口技能写清输入、成果、交付清单与卡住时的约定。"""
    text = (ARTISANS / artisan_id / "skills" / f"{artisan_id}-artisan" / "SKILL.md").read_text(
        encoding="utf-8")
    for needle in ("inputs/", "outputs/", "outputs/manifest.json", "outputs/blocked.json",
                   '"needs"', '"artifacts"', '"path"', '"name"', '"kind"'):
        assert needle in text, needle
    assert "pptx" not in text
    example = re.search(r"```json\n\s*(.+?)\n\s*```", text, re.DOTALL)
    assert example is not None
    DeliveryManifest.model_validate(json.loads(example.group(1)))


@pytest.mark.parametrize("artisan_id", sorted(COPIED))
async def test_skills_load_in_taifeng(artisan_id: str) -> None:
    """技能目录能被 taifeng 的技能登记处加载，入口与照抄的技能都在。"""
    registry = await taifeng.FilesystemSkillRegistry.load(ARTISANS / artisan_id / "skills")
    snapshot = registry.snapshot()
    for skill in (f"{artisan_id}-artisan", *COPIED[artisan_id]):
        assert snapshot.get(skill) is not None, skill


def test_plugins_do_not_import_contexts() -> None:
    """``plugins/artisans`` 下的 Python 不引用 ``server.``（红线 1：匠人只是数据与进程外脚本）。"""
    pattern = re.compile(r"^\s*(from|import)\s+server(\.|\s|$)", re.MULTILINE)
    py_files = list(ARTISANS.rglob("*.py"))
    assert py_files
    for path in py_files:
        assert not pattern.search(path.read_text(encoding="utf-8")), path
    init = ast.parse((ARTISANS / "__init__.py").read_text(encoding="utf-8"))
    imports = [n for n in ast.walk(init) if isinstance(n, ast.Import | ast.ImportFrom)]
    assert all(isinstance(n, ast.ImportFrom) and n.module == "__future__" for n in imports)
