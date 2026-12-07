"""「空间」工作台（/space）：真脚本行为测试与后端前缀路由验证。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.api.console import register_console_routes
from web import static_dir

HERE = Path(__file__).parent


def _node() -> str:
    """取 node 可执行文件；没有就跳过。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js")
    return node


def test_space_behavior() -> None:
    """/space 顶栏入口、五页签、文件阅读/编辑/版本切换、项目聚合、待办勾选、人物备注与关系图谱联动。"""
    node = _node()
    result = subprocess.run(
        [node, str(HERE / "space_behavior.cjs")],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "space behavior passed" in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("path", ["/space", "/space/files", "/space/matters", "/space/todos", "/space/people", "/space/graph"])
def test_space_routes_serve_v1_shell(path: str) -> None:
    """第一版主壳开启时，/space 与各子页签路径均返回 v1/index.html，刷新不 404。"""
    app = FastAPI()
    register_console_routes(app, static_dir(), v1_shell=True)
    client = TestClient(app)
    resp = client.get(path)
    assert resp.status_code == 200
    assert 'id="xv1-page"' in resp.text
    assert resp.headers.get("x-frame-options") == "DENY"


def test_wysiwyg_editor_vendor_bundle_served() -> None:
    """所见即所得块级编辑器静态产物存在、经 /assets 正常提供且带防嵌入头。"""
    bundle = static_dir() / "vendor" / "editor" / "xuanpu-editor.min.js"
    assert bundle.is_file() and bundle.stat().st_size > 10_000
    app = FastAPI()
    register_console_routes(app, static_dir(), v1_shell=True)
    client = TestClient(app)
    resp = client.get("/assets/vendor/editor/xuanpu-editor.min.js")
    assert resp.status_code == 200
    assert "mountEditor" in resp.text
    assert resp.headers.get("x-frame-options") == "DENY"
