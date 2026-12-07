"""进程外浏览器沙盒客户端 ``SandboxedBrowserClient``（实现 ``BrowserSandboxPort``；M2）。

严格执行红线 1 与 M2 验收第 3、5 条：
- 内核进程永不 ``import playwright``；Playwright 只在 ``plugins/browser/worker.py`` 独立子进程按需加载；
- 每次读网页先在内核侧做 URL 协议/地址预检并过 ``Gate.decide``（``EffectClass.SEARCH``）；
- worker 侧复用 ``addresses.py`` / ``egress.py`` 同级 DNS IP 校验拦截内网、回环、云元数据与 302 重定向；
- 返回结果一律标 ``Label(scope.compartment, "external")``，并在 ``Gate.record`` 中留痕。
"""

from __future__ import annotations

import hashlib
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import anyio

from plugins.connections.web.addresses import check_url, host_of
from server.kernel.connectors.sources import Observation
from server.kernel.connectors.web import WebReadRefused
from server.kernel.errors import RuntimeUnavailableError
from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.plugins.workers.pool import (
    ScopedWorkerPool,
    WorkerCallError,
    WorkerLaunchSpec,
    WorkerRpcError,
)
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import OwnerId, Scope

logger = logging.getLogger(__name__)

_BROWSER_PLUGIN_DIR = Path(__file__).resolve().parents[4] / "plugins" / "browser"
_RECORD_SECONDS = 5.0
_DEFAULT_PORTS = (80, 443)


class BrowserRuntimeMissingError(RuntimeUnavailableError):
    """未安装 Playwright 或浏览器二进制时返回明确错误码，不影响内核启动与静态网页读取。"""

    code = "browser_runtime_missing"


def _origin_of(scope: Scope) -> Origin:
    """按执行者定浏览器读取的来源。"""
    if scope.actor.kind == "owner" and scope.actor.id:
        return Origin.OWNER_SAID
    return Origin.BUTLER_DRAFTED


class SandboxedBrowserClient:
    """进程外浏览器沙盒客户端（实现 ``BrowserSandboxPort``）。"""

    def __init__(
        self,
        *,
        pool: ScopedWorkerPool,
        gate: Callable[[], Gate],
        clock: Callable[[], datetime],
        max_pages: int = 2,
        timeout_seconds: float = 30.0,
        ports: tuple[int, ...] = _DEFAULT_PORTS,
        python: str = sys.executable,
    ) -> None:
        """注入 worker 池、延迟取闸门、时钟与单次页面/超时限制。"""
        self._pool = pool
        self._gate = gate
        self._clock = clock
        self._max_pages = max_pages
        self._timeout = timeout_seconds
        self._ports = ports
        self._python = python

    def _launch_spec(self) -> WorkerLaunchSpec:
        """构造浏览器 worker 沙盒启动描述。"""
        return WorkerLaunchSpec(
            plugin_id="xuanpu.browser",
            version="1.0.0",
            argv=(self._python, "-u", str(_BROWSER_PLUGIN_DIR / "worker.py")),
            network=True,
            readable_roots=(_BROWSER_PLUGIN_DIR,),
        )

    async def health(self, owner_id: OwnerId) -> dict[str, Any]:
        """探活浏览器 worker；缺 Playwright 时返回明确 ``browser_runtime_missing``。"""
        return await self._pool.call(owner_id, self._launch_spec(), "health", {})

    async def read_rendered(
        self, scope: Scope, url: str, *, purpose: UsagePurpose
    ) -> Observation:
        """在进程外浏览器 worker 中只读渲染并抽取网页文本，结果一律标 ``trust="external"``。"""
        parts = check_url(url, ports=self._ports)
        gate = self._gate()
        decision = await gate.decide(
            GateRequest(
                scope=scope,
                effect=EffectClass.SEARCH,
                action="browser.read",
                target=None,
                input_labels=(),
                origin=_origin_of(scope),
                summary=f"用浏览器读一个网页（主机 {host_of(parts)}）",
                change="none",
                purpose=purpose,
            )
        )
        if decision.verdict != "allow":
            raise WebReadRefused("gate_denied", message=decision.reason)

        try:
            result = await self._pool.call(
                scope.owner_id,
                self._launch_spec(),
                "read_rendered",
                {
                    "url": url,
                    "max_pages": self._max_pages,
                    "timeout_seconds": self._timeout,
                    "ports": list(self._ports),
                },
                timeout_seconds=self._timeout + 5.0,
            )
        except WorkerRpcError as exc:
            await self._record(gate, scope, decision.decision_id, "failed", None)
            if exc.rpc_code == "browser_runtime_missing":
                raise BrowserRuntimeMissingError(str(exc)) from None
            reason = exc.rpc_code if exc.rpc_code in (
                "scheme", "private_address", "timeout", "too_large", "not_text", "http_error"
            ) else "http_error"
            raise WebReadRefused(reason, message=str(exc)) from None  # type: ignore[arg-type]
        except WorkerCallError as exc:
            await self._record(gate, scope, decision.decision_id, "failed", None)
            raise WebReadRefused("http_error", message=str(exc)) from exc
        except BaseException:
            await self._record(gate, scope, decision.decision_id, "failed", None)
            raise

        final_url = str(result.get("final_url") or url)
        # 内核侧对最终落地 URL 再做一次复核，确保重定向落点绝不指向内网
        final_parts = check_url(final_url, ports=self._ports)
        title = str(result.get("title") or "").strip()
        text = str(result.get("text") or "").strip()
        summary = f"{title}\n{text}" if title and not text.startswith(title) else text
        observation = Observation(
            source="browser",
            external_id=hashlib.sha256(final_url.encode("utf-8")).hexdigest()[:16],
            kind="page",
            summary=summary[:12_000],
            ref=final_url,
            fetched_at=self._clock(),
            label=Label(scope.compartment, "external"),
        )
        await self._record(
            gate, scope, decision.decision_id, "done", f"host:{host_of(final_parts)}"
        )
        return observation

    @staticmethod
    async def _record(
        gate: Gate, scope: Scope, decision_id: str, outcome: str, receipt_ref: str | None
    ) -> None:
        """屏蔽取消写留痕，避免失败路径吞掉原异常。"""
        with anyio.move_on_after(_RECORD_SECONDS, shield=True):
            await gate.record(
                scope,
                decision_id,
                outcome=outcome,  # type: ignore[arg-type]
                receipt_ref=receipt_ref,
            )


def _final_host(url: str) -> str:
    """规范化提取主机名供辅助调试。"""
    return host_of(urlsplit(url))
