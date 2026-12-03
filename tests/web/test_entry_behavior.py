"""极简入口：真实脚本行为（Node）与静态约束（资源齐全、指纹、只调文档里的接口、不加载功能页脚本）。"""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from web import static_dir

COURTYARD_SCRIPTS = ["courtyard-art.js", "courtyard-model.js", "courtyard-scene.js", "stage-skins.js", "skins/control-center/skin.js", "courtyard-card.js", "courtyard-stage.js"]
ENTRY_SCRIPTS = ["entry.js", "workspace-chat-context.js", "plugin-host.js", "builtin-plugins.js", "bubble-format.js", "entry-attachments.js", "entry-notifications.js", "capture-card.js", "people-graph.js", "contacts-drawer.js", "board-drawer.js", "workbench-drawer.js", "cards.js", "module-cards.js", "collab-cards.js", *COURTYARD_SCRIPTS, "progress-card.js", "dashboard.js", "tips.js", "entry-boot.js"]


def test_entry_behavior() -> None:
    """概览、发送与确认卡、列表卡带版本、进展卡与刷新恢复、身份切换丢弃旧结果、管家不可用保留输入。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    result = subprocess.run(
        [node, str(Path(__file__).with_name("entry_behavior.cjs")), str(static_dir())],
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "entry behavior passed" in result.stdout, result.stdout + result.stderr


def test_entry_assets_and_fingerprints() -> None:
    """新页只引用自己的脚本与样式（统一走 /assets/ 路径），地址指纹跟随实际字节；默认不加载功能页脚本。"""
    directory = static_dir()
    html = (directory / "entry.html").read_text(encoding="utf-8")
    urls = re.findall(r'(?:src|href)="(/assets/[^"]+\.(?:js|css)\?v=[0-9a-f]{16})"', html)
    names = [url.split("?")[0].removeprefix("/assets/") for url in urls]
    assert names == ["entry.css", "courtyard.css", "workspace-chat-context.css", *ENTRY_SCRIPTS]
    for url in urls:
        name = url.split("?")[0].removeprefix("/assets/")
        digest = hashlib.sha256((directory / name).read_bytes()).hexdigest()[:16]
        assert url == "/assets/" + name + "?v=" + digest, name
    for classic in ("app.js", "workspace.js", "reminders.js", "finance.js"):
        assert classic not in html


def test_entry_has_four_parts_and_more_link() -> None:
    """首屏四样（概览、对话、提示、输入）；「更多」进入 /workspace 完整工作台。"""
    html = (static_dir() / "entry.html").read_text(encoding="utf-8")
    for part in ('id="overview"', 'id="transcript"', 'id="tips"', 'id="composer"'):
        assert part in html
    assert 'href="/workspace"' in html and ">更多<" in html


def test_entry_only_uses_original_endpoints() -> None:
    """卡片调用的都是原模块接口；不新增写接口。"""
    script = "\n".join((static_dir() / name).read_text(encoding="utf-8") for name in ENTRY_SCRIPTS)
    paths = set(re.findall(r'["`](/v1/[a-z-]+(?:/[a-z-]+)?)', script))
    assert paths <= {
        "/v1/me", "/v1/auth/logout", "/v1/auth/feishu", "/v1/auth/password", "/v1/workspace/messages", "/v1/workspace/items",
        "/v1/workspace/files", "/v1/workspace/settings", "/v1/assistant/messages", "/v1/assistant/proposals", "/v1/assistant/pending",
        "/v1/workspace/input-context", "/v1/workspace/file-search",
        "/v1/assistant/actions", "/v1/assistant/dispatches", "/v1/assistant/groups", "/v1/assistant/artisans",
        "/v1/assistant/task-boards", "/v1/artifacts", "/v1/diagnostics/failed-transcripts", "/v1/releases/artisan",
        "/v1/plugins", "/v1/plugins/ui", "/v1/plugins/bridge",
        "/v1/reminders", "/v1/notifications", "/v1/notifications/events", "/v1/work-tasks", "/v1/traces", "/v1/dashboard",
        "/v1/proactive", "/v1/task-definitions", "/v1/me/connections", "/v1/shared-matters",
        "/v1/handoffs", "/v1/approval-requests", "/v1/organization/people", "/v1/approval-policies",
        "/v1/people", "/v1/people/orgs", "/v1/people/notes", "/v1/people/graph", "/v1/people/import", "/v1/people/google",
        "/v1/me/knowledge", "/v1/me/work-memory",
        # 只读探测：能力市场第一版默认关（L14），开着才给管理员出入口
        "/v1/marketplace/items",
    }, paths


def test_workspace_item_writes_use_served_methods() -> None:
    """前端改单条工作台记录用的方法，服务端必须真有这条路由（小院勾待办曾发 PATCH 而服务端只有 PUT）。"""
    root = Path(__file__).resolve().parents[2]
    source = (root / "server" / "api" / "workspace.py").read_text(encoding="utf-8")
    served = {m.upper() for m in re.findall(r"@router\.(\w+)\(\"/items/\{item_id\}", source)}
    used: set[tuple[str, str]] = set()
    for script in static_dir().rglob("*.js"):
        if "vendor" in script.parts:
            continue
        text = script.read_text(encoding="utf-8")
        # 两种写法：字符串拼接 "/v1/workspace/items/" + id，与模板字符串 `${workspaceBase}/items/${id}`
        patterns = (
            r'"(GET|POST|PUT|PATCH|DELETE)",\s*"/v1/workspace/items/"\s*\+',
            r'"(GET|POST|PUT|PATCH|DELETE)",\s*`\$\{workspaceBase\}/items/\$\{',
        )
        for pattern in patterns:
            used.update((script.name, method) for method in re.findall(pattern, text))
    assert {name for name, _ in used} >= {"workspace.js", "workspace-forms.js", "courtyard-stage.js"}, sorted(used)
    assert {m for _, m in used} <= served, sorted(used)
    assert all(m != "PUT" for _, m in used), "新代码用 PATCH；PUT 只留给旧客户端"
