"""进程外浏览器沙盒 worker（M2；``isolation: process``）。

安全边界：
1. 本模块仅运行在独立沙盒/worker 子进程内，内核主进程绝不导入本模块或 ``playwright``；
2. 仅在真正需要渲染时按需 ``import playwright``；未安装 Playwright 或浏览器二进制时，
   ``health`` 返回 ``ok=False, code="browser_runtime_missing"``，不影响内核启动与静态读网页；
3. 复用 ``plugins.connections.web.addresses`` 与 ``egress.GuardedBackend`` 同级 DNS IP 校验，
   禁止 ``file:`` / ``javascript:`` / ``data:``，拒绝回环/内网/链路本地/云元数据 IP 及 302 重定向到内网；
4. 单次最多打开 ``max_pages`` 页，只做只读可见文本抽取，输出恒标 ``trust="external"``。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from typing import Any
from urllib.parse import urljoin

import httpcore

from plugins.connections.web.addresses import check_url, host_of
from plugins.connections.web.egress import GuardedBackend
from server.kernel.connectors.web import WebReadRefused

_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_DEFAULT_PORTS = (80, 443)
_MAX_REDIRECTS = 5
_MAX_TEXT_CHARS = 12_000


def _playwright_installed() -> bool:
    """检查当前 worker 进程环境里是否安装了 ``playwright`` 包。"""
    return importlib.util.find_spec("playwright") is not None


async def _preflight_url(
    url: str,
    *,
    ports: tuple[int, ...],
    timeout_seconds: float,
    max_redirects: int = _MAX_REDIRECTS,
) -> str:
    """在拉起浏览器之前，用 ``GuardedBackend`` 走一遍连接级 DNS IP 校验与重定向链核查。

    拦截回环、内网、链路本地、云元数据 IP 以及公网 302 跳转到内网的 SSRF 攻击，
    确保 0 字节内网响应进入观测。
    """
    current = url
    backend = GuardedBackend()
    async with httpcore.AsyncConnectionPool(network_backend=backend, retries=0) as pool:
        for _ in range(max_redirects + 1):
            parts = check_url(current, ports=ports)
            host = host_of(parts)
            target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
            req_url = httpcore.URL(
                scheme=parts.scheme.casefold(),
                host=host,
                port=parts.port,
                target=target,
            )
            headers = [(b"Host", host.encode("ascii")), (b"User-Agent", b"XuanpuBrowser/1.0")]
            try:
                async with pool.stream(
                    "GET", req_url, headers=headers, extensions={"timeout": {"connect": timeout_seconds, "read": timeout_seconds}}
                ) as resp:
                    if resp.status not in _REDIRECTS:
                        return current
                    location = next(
                        (v.decode("latin-1") for k, v in resp.headers if k.lower() == b"location"),
                        None,
                    )
                    if not location:
                        raise WebReadRefused("http_error", http_status=resp.status, message="重定向缺少去处")
                    current = urljoin(current, location.strip())
            except WebReadRefused:
                raise
            except Exception as exc:
                raise WebReadRefused("http_error", message=f"浏览器预检连接失败：{type(exc).__name__}") from exc
    raise WebReadRefused("http_error", message="重定向次数过多")


async def _render_with_playwright(
    url: str,
    *,
    ports: tuple[int, ...],
    max_pages: int,
    timeout_seconds: float,
) -> dict[str, Any]:
    """在独立 worker 进程内按需加载 Playwright 渲染页面并只读抽取可见文本。"""
    try:
        from playwright.async_api import async_playwright  # type: ignore[import-not-found]
    except ImportError as exc:
        raise _WorkerError("browser_runtime_missing", "未安装 Playwright 浏览器运行环境") from exc

    backend = GuardedBackend()
    opened_pages = 0

    async def _guard_route(route: Any) -> None:
        """拦截页面内每个导航与子资源请求，逐一做 URL 与 DNS IP 复检。"""
        req_url = str(route.request.url)
        try:
            parts = check_url(req_url, ports=ports)
            port = parts.port or (443 if parts.scheme.casefold() == "https" else 80)
            await backend._vetted_ip(host_of(parts), port)  # noqa: SLF001
        except WebReadRefused:
            await route.abort("blockedbyclient")
            return
        await route.continue_()

    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                context = await browser.new_context(java_script_enabled=True)
                await context.route("**/*", _guard_route)

                def _on_page(new_page: Any) -> None:
                    nonlocal opened_pages
                    opened_pages += 1
                    if opened_pages > max_pages:
                        asyncio.create_task(new_page.close())

                context.on("page", _on_page)
                page = await context.new_page()
                opened_pages += 1
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=int(timeout_seconds * 1000),
                )
                final_url = str(page.url)
                check_url(final_url, ports=ports)
                title = str(await page.title())[:200]
                text = str(await page.inner_text("body"))[:_MAX_TEXT_CHARS]
                return {
                    "final_url": final_url,
                    "title": title,
                    "text": text,
                    "trust": "external",
                }
            finally:
                await browser.close()
    except WebReadRefused:
        raise
    except _WorkerError:
        raise
    except Exception as exc:
        msg = str(exc)
        if "Executable doesn't exist" in msg or "playwright install" in msg.lower():
            raise _WorkerError("browser_runtime_missing", "缺少 Playwright 浏览器二进制文件") from exc
        raise _WorkerError("http_error", f"浏览器渲染失败：{type(exc).__name__}") from exc


class _WorkerError(Exception):
    """浏览器 worker 结构化错误。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


async def handle_request(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """分派单条浏览器 worker JSON-RPC 请求。"""
    if method == "health":
        if not _playwright_installed():
            return {
                "ok": False,
                "code": "browser_runtime_missing",
                "message": "当前环境未安装 Playwright，浏览器沙盒按需不可用",
            }
        return {"ok": True, "code": "ok"}

    if method == "read_rendered":
        url = str(params.get("url") or "").strip()
        ports_raw = params.get("ports") or list(_DEFAULT_PORTS)
        ports = tuple(int(p) for p in ports_raw)
        max_pages = max(1, int(params.get("max_pages") or 2))
        timeout_seconds = float(params.get("timeout_seconds") or 20.0)
        # 1. URL 语法与内网/协议校验
        check_url(url, ports=ports)
        # 2. 连接级 DNS 解析与重定向 SSRF 复检（哪怕本地没装 Playwright 也能 100% 拦下 SSRF）
        final_url = await _preflight_url(url, ports=ports, timeout_seconds=timeout_seconds)
        check_url(final_url, ports=ports)
        # 3. 进程内按需加载 Playwright 渲染
        return await _render_with_playwright(
            final_url, ports=ports, max_pages=max_pages, timeout_seconds=timeout_seconds
        )

    raise _WorkerError("invalid_request", f"不支持的方法：{method}")


async def _serve_stdio() -> None:
    """行分隔 JSON-RPC 2.0 over stdio 主循环。"""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)

    while True:
        raw = await reader.readline()
        if not raw:
            break
        req_id: Any = None
        try:
            msg = json.loads(raw.decode("utf-8"))
            req_id = msg.get("id")
            method = str(msg.get("method") or "")
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            result = await handle_request(method, params)
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "result": result}
        except WebReadRefused as exc:
            reply = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": exc.reason,
                    "message": str(exc),
                    "data": {"reason": exc.reason, "trust": "external"},
                },
            }
        except _WorkerError as exc:
            reply = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": exc.code,
                    "message": str(exc),
                    "data": {"trust": "external"},
                },
            }
        except Exception as exc:
            reply = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": "worker_error",
                    "message": f"{type(exc).__name__}: {exc}",
                    "data": {"trust": "external"},
                },
            }
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
        sys.stdout.flush()


def main() -> None:
    """浏览器 worker 子进程入口。"""
    asyncio.run(_serve_stdio())


if __name__ == "__main__":
    main()
