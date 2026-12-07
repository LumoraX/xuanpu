"""进程外连接器 JSON-RPC 宿主 ``OutOfProcessConnectorHost``（M2）。

严格执行长期凭据零驻留原则（M2 设计稿 5.2 节）：
- 长期 refresh token 与客户端密钥永远留在内核 ``SecretVault`` / ``TokenService``；
- worker 子进程只拿最小环境变量，不接触数据库 DSN 与保管库；
- 每次调用经 stdio JSON-RPC 参数按次传入短期 ``access_token``（或当次 API key），
  worker 在处理完该次请求后立即丢弃。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from server.kernel.connectors.outbound import SendRejected
from server.kernel.connectors.sources import (
    OutwardNotAllowed,
    ReauthRequired,
    SearchUnavailable,
    SourceWriteFailed,
)
from server.kernel.errors import InvalidRequestError, PlatformError
from server.kernel.plugins.workers.pool import (
    ScopedWorkerPool,
    WorkerCallError,
    WorkerLaunchSpec,
    WorkerRpcError,
)

if TYPE_CHECKING:
    from server.kernel.scope import OwnerId

_PLUGINS_CONNECTIONS_ROOT = Path(__file__).resolve().parents[4] / "plugins" / "connections"

_CONNECTOR_MODULES: dict[str, tuple[str, str]] = {
    "google": ("google", "plugins.connections.google.worker"),
    "feishu": ("feishu", "plugins.connections.feishu.worker"),
    "search": ("search", "plugins.connections.search.worker"),
    "web": ("web", "plugins.connections.web.worker"),
}


class ConnectorWorkerUnavailable(PlatformError):
    """连接器进程外 worker 调用失败（带 ``uncertain`` 标记供过闸层判定 ``unknown``）。"""

    code = "connector_worker_unavailable"
    status = 502

    def __init__(self, message: str, *, retryable: bool = True, uncertain: bool = False) -> None:
        """记下是否可重试及结果是否不明。"""
        super().__init__(message)
        self.retryable = retryable
        self.uncertain = uncertain


def _map_rpc_error(exc: WorkerRpcError) -> BaseException:
    """把 worker 返回的结构化 JSON-RPC 错误还原成内核连接契约异常。"""
    code = exc.rpc_code
    data = exc.data
    if code == "reauth_required":
        return ReauthRequired(str(data.get("connection_id") or ""), str(exc))
    if code == "outward_not_allowed":
        return OutwardNotAllowed(str(exc))
    if code == "send_rejected":
        return SendRejected(
            str(data.get("reject_code") or "rejected"),
            retryable=bool(data.get("retryable", False)),
            message=str(exc),
        )
    if code == "source_write_failed":
        return SourceWriteFailed(bool(data.get("retryable", False)), str(exc))
    if code == "search_unavailable":
        reason = str(data.get("reason") or "no_provider")
        if reason not in ("off", "model_lacks_search", "no_provider"):
            reason = "no_provider"
        return SearchUnavailable(reason, str(exc))  # type: ignore[arg-type]
    if code == "invalid_request":
        return InvalidRequestError(str(exc))
    return ConnectorWorkerUnavailable(
        str(exc),
        retryable=bool(data.get("retryable", False)),
        uncertain=bool(data.get("uncertain", False)),
    )


class OutOfProcessConnectorHost:
    """面向四个一方连接的进程外 worker 调度宿主。"""

    def __init__(
        self,
        pool: ScopedWorkerPool,
        *,
        python: str = sys.executable,
        version: str = "1.0.0",
        base_urls: dict[str, str] | None = None,
    ) -> None:
        """注入 worker 池、Python 解释器与可选测试覆盖端点（仅测试用本地回环服务）。"""
        self._pool = pool
        self._python = python
        self._version = version
        self._base_urls = dict(base_urls or {})

    def _spec_for(self, provider: str) -> WorkerLaunchSpec:
        """为一方连接构造沙盒启动描述（允许出网，但零宿主凭据与零数据库句柄）。"""
        if provider not in _CONNECTOR_MODULES:
            raise InvalidRequestError(f"未知的进程外连接器：{provider!r}")
        subdir, module_name = _CONNECTOR_MODULES[provider]
        plugin_dir = _PLUGINS_CONNECTIONS_ROOT / subdir
        return WorkerLaunchSpec(
            plugin_id=f"xuanpu.connection.{provider}",
            version=self._version,
            argv=(self._python, "-u", "-m", module_name),
            network=True,
            readable_roots=(plugin_dir, _PLUGINS_CONNECTIONS_ROOT / "_common"),
        )

    async def invoke(
        self,
        owner_id: OwnerId,
        provider: str,
        method: str,
        *,
        args: dict[str, Any],
        ephemeral_auth: dict[str, Any] | None = None,
        is_write: bool = False,
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        """向进程外连接器发起单次 RPC 调用；短期令牌仅在本次参数中传递。"""
        params: dict[str, Any] = {"args": args}
        if ephemeral_auth is not None:
            params["auth"] = ephemeral_auth
        if provider in self._base_urls:
            params["base_url_override"] = self._base_urls[provider]
        try:
            return await self._pool.call(
                owner_id,
                self._spec_for(provider),
                method,
                params,
                timeout_seconds=timeout_seconds,
                uncertain_on_crash=is_write,
            )
        except WorkerRpcError as exc:
            raise _map_rpc_error(exc) from None
        except WorkerCallError as exc:
            raise ConnectorWorkerUnavailable(
                str(exc), retryable=exc.retryable, uncertain=exc.uncertain
            ) from exc

    async def health(self, owner_id: OwnerId, provider: str) -> dict[str, Any]:
        """对连接器 worker 执行一次探活。"""
        return await self._pool.call(owner_id, self._spec_for(provider), "health", {})
