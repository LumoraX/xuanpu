"""舞台皮肤（stage-skin 槽位）：宿主行为、控制中心的纯逻辑、随平台分发的三维引擎与模块边界。"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from web import static_dir

SKIN_DIR = "skins/control-center"
EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "stage-skin-demo"
MODULES = ("main.js", "kit.js", "fx.js", "room.js", "bots.js", "wall.js", "hud.js", "model.js")


def _node(script: str, marker: str, target: Path | None = None) -> None:
    """在 Node 里跑真实脚本，没有 Node 时跳过。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js")
    result = subprocess.run(
        [node, str(Path(__file__).with_name(script)), str(target or static_dir())],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker in result.stdout, result.stdout + result.stderr


def test_stage_skin_host_behavior() -> None:
    """默认小院、只存舞台字段、退回小院、iframe 皮肤的消息与权限、真实舞台换皮肤时补齐事实。"""
    _node("stage_skins_behavior.cjs", "stage skins passed")


def test_control_center_model() -> None:
    """舱位、去哪干什么、回放剪裁、时间线、大屏内容与布置。"""
    _node("control_center_model.mjs", "control center model passed")


def test_three_is_vendored_with_license() -> None:
    """三维引擎随平台分发：MIT 许可在，扩展改成相对路径，不靠 import map 或外网。"""
    vendor = static_dir() / "vendor/three"
    assert "MIT License" in (vendor / "LICENSE").read_text(encoding="utf-8")
    assert 'const t="160"' in (vendor / "three.module.min.js").read_text(encoding="utf-8")[:400]
    for addon in ("CSS3DRenderer.js", "RoundedBoxGeometry.js"):
        text = (vendor / addon).read_text(encoding="utf-8")
        assert "from './three.module.min.js'" in text and "from 'three'" not in text, addon


def test_control_center_modules_stay_local() -> None:
    """控制中心的模块只引用本目录与 vendor 里的文件，不连外网、不碰登录态与页面外的东西。"""
    directory = static_dir() / SKIN_DIR
    for name in (*MODULES, "skin.js", "skin.css"):
        text = (directory / name).read_text(encoding="utf-8")
        assert not re.search(r"https?://(?!www\.w3\.org/2000/svg)", text), name
        assert "document.cookie" not in text and "localStorage" not in text and "eval(" not in text, name
    for name in MODULES:
        for spec in re.findall(r'^import .* from "([^"]+)";$', (directory / name).read_text(encoding="utf-8"), re.M):
            assert spec.startswith("./") or spec.startswith("../../vendor/three/"), (name, spec)
            assert (directory / spec).resolve().is_file(), (name, spec)


def test_control_center_css_is_scoped() -> None:
    """皮肤样式只作用在自己的根节点里（以及挂上它时舞台容器的尺寸）。"""
    css = (static_dir() / SKIN_DIR / "skin.css").read_text(encoding="utf-8")
    body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    body = re.sub(r"@keyframes[^{]+\{(?:[^{}]*\{[^}]*\})*[^}]*\}", "", body)
    for selector_group in re.findall(r"([^{}]+)\{[^{}]*\}", body):
        for selector in selector_group.split(","):
            s = selector.strip()
            if not s or s.startswith("@"):
                continue
            assert s.startswith(".cc-") or s.startswith(".cy-stage.cc-on") or s.startswith(".stage .cy-stage.cc-on"), s


def test_example_skin_package_is_valid() -> None:
    """样例皮肤包通过校验且没有提醒：它是给人照着写的。"""
    from spec import pack_package, validate_package

    report = validate_package(EXAMPLE)
    assert report.errors == () and report.warnings == () and report.ok
    manifest_ui = report.manifest.spec.ui if report.manifest else None
    assert manifest_ui is not None and manifest_ui.plugins[0].slot == "stage-skin"
    archive = pack_package(EXAMPLE)
    assert archive


def test_example_skin_speaks_the_protocol() -> None:
    """样例皮肤一加载就说 ready，按事实画出谁在干什么，点击交回宿主。"""
    _node("stage_skin_example.cjs", "stage skin example passed", EXAMPLE / "ui/duty-board/index.html")


def test_validate_relative_package_with_ui(monkeypatch: pytest.MonkeyPatch) -> None:
    """相对路径传进来校验带 ui/ 的包不出错（之前会因为一边解析了绝对路径一边没有而崩溃）。"""
    from spec import validate_package

    monkeypatch.chdir(EXAMPLE.parent)
    assert validate_package(Path("stage-skin-demo")).ok
