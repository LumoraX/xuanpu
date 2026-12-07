"""进程外浏览器沙盒 SSRF 防护、零内核 ``playwright`` 静态/动态检查与统一清单校验（M2 验收第 3、5 条）。"""

from __future__ import annotations

import ast
import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from plugins.browser.worker import handle_request as browser_worker_handle
from server.kernel.connectors.web import WebReadRefused
from server.kernel.models.ports import UsagePurpose
from server.kernel.plugins.workers.browser_client import (
    BrowserRuntimeMissingError,
    SandboxedBrowserClient,
)
from server.kernel.plugins.workers.pool import ScopedWorkerPool
from spec.plugin import parse_plugin_manifest
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for

REPO_ROOT = Path(__file__).resolve().parents[3]
OWNER = scope_for("own_a")
T0 = datetime(2026, 12, 7, 10, tzinfo=UTC)


def test_server_has_zero_playwright_imports() -> None:
    """AST 扫描 ``server/``：除已封存的旧 ``builtin/browser_plugin.py`` 外 0 处 ``import playwright``。"""
    archived = "server/kernel/plugins/builtin/browser_plugin.py"
    hits: list[str] = []
    for path in sorted((REPO_ROOT / "server").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(REPO_ROOT).as_posix()
        if rel == archived:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(
                a.name == "playwright" or a.name.startswith("playwright.") for a in node.names
            ):
                hits.append(f"{rel}:{node.lineno}")
            elif isinstance(node, ast.ImportFrom) and node.module and (
                node.module == "playwright" or node.module.startswith("playwright.")
            ):
                hits.append(f"{rel}:{node.lineno}")
    assert hits == []


def test_unified_manifests_for_browser_connections_and_artisans() -> None:
    """浏览器、四个一方连接、四位匠人的清单全部通过 ``parse_plugin_manifest`` 严格校验。"""
    paths = [
        REPO_ROOT / "plugins/browser/xuanpu.yaml",
        REPO_ROOT / "plugins/connections/feishu/xuanpu.yaml",
        REPO_ROOT / "plugins/connections/google/xuanpu.yaml",
        REPO_ROOT / "plugins/connections/search/xuanpu.yaml",
        REPO_ROOT / "plugins/connections/web/xuanpu.yaml",
        REPO_ROOT / "plugins/artisans/document/xuanpu.yaml",
        REPO_ROOT / "plugins/artisans/report/xuanpu.yaml",
        REPO_ROOT / "plugins/artisans/researcher/xuanpu.yaml",
        REPO_ROOT / "plugins/artisans/sheet/xuanpu.yaml",
    ]
    for path in paths:
        manifest = parse_plugin_manifest(path.read_text(encoding="utf-8"))
        assert manifest.id and manifest.version


@pytest.mark.parametrize(
    "bad_url,expected_reason",
    [
        ("http://127.0.0.1/", "private_address"),
        ("http://169.254.169.254/latest/meta-data/", "private_address"),
        ("http://10.0.0.1/internal", "private_address"),
        ("http://localhost:8080/admin", "private_address"),
        ("file:///etc/passwd", "scheme"),
        ("javascript:alert(1)", "scheme"),
        ("data:text/html,<h1>x</h1>", "scheme"),
    ],
)
async def test_browser_client_blocks_ssrf_and_bad_schemes(
    bad_url: str, expected_reason: str
) -> None:
    """进程外浏览器客户端拒绝回环、内网、云元数据 IP 与非 http(s) 协议，且主进程不导入 playwright。"""
    pool = ScopedWorkerPool()
    gate = TableGate(FakeBudget())
    client = SandboxedBrowserClient(pool=pool, gate=lambda: gate, clock=lambda: T0)
    try:
        with pytest.raises(WebReadRefused) as caught:
            await client.read_rendered(OWNER, bad_url, purpose=UsagePurpose.OWNER_TASK)
        assert caught.value.reason == expected_reason
        assert "playwright" not in sys.modules
    finally:
        await pool.close()


async def test_browser_worker_blocks_302_redirect_to_private_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """公网 URL 返回 302 跳转到 ``http://10.0.0.1/secret`` 时，worker 在连接级预检即拒绝，0 字节内网响应进入观测。"""
    # 起一个本地临时 HTTP 服务模拟公网站点返回 302 -> http://10.0.0.1/secret，
    # 并在测试里把公网域名解析指向 127.0.0.1（仅绕过第一跳解析以便触发真实 302，第二跳仍用真 check_url 拦 10.0.0.1）
    async def _handle_http(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        await reader.read(4096)
        writer.write(
            b"HTTP/1.1 302 Found\r\n"
            b"Location: http://10.0.0.1/secret\r\n"
            b"Content-Length: 0\r\n"
            b"Connection: close\r\n\r\n"
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_handle_http, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    import plugins.browser.worker as worker_mod

    class _FirstHopLocalBackend(worker_mod.GuardedBackend):
        """测试专用：允许第一跳连接到本地 302 模拟服务器，其余地址走真 IP 校验。"""

        async def _vetted_ip(self, host: str, port_num: int) -> str:
            if host == "public-redirect.example.com":
                return "127.0.0.1"
            return await super()._vetted_ip(host, port_num)

    monkeypatch.setattr(worker_mod, "GuardedBackend", _FirstHopLocalBackend)
    try:
        with pytest.raises(WebReadRefused) as caught:
            await browser_worker_handle(
                "read_rendered",
                {
                    "url": f"http://public-redirect.example.com:{port}/start",
                    "ports": [80, 443, port],
                    "max_pages": 2,
                    "timeout_seconds": 5,
                },
            )
        assert caught.value.reason == "private_address"
    finally:
        server.close()
        await server.wait_closed()


async def test_browser_health_reports_runtime_missing_without_importing_playwright() -> None:
    """进程外浏览器探活：独立子进程运行，缺 Playwright 时明确报 ``browser_runtime_missing``，不污染主进程。"""
    pool = ScopedWorkerPool()
    gate = TableGate(FakeBudget())
    client = SandboxedBrowserClient(pool=pool, gate=lambda: gate, clock=lambda: T0)
    try:
        health = await client.health(OWNER.owner_id)
        assert "playwright" not in sys.modules
        if not health.get("ok"):
            assert health.get("code") == "browser_runtime_missing"
        else:
            assert health.get("code") == "ok"
    finally:
        await pool.close()
    assert BrowserRuntimeMissingError.code == "browser_runtime_missing"
