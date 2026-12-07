"""读网页进程外连接器 worker（M2；stdio JSON-RPC 2.0）。

静态网页抓取与正文抽取移出内核进程运行，保留完整的 ``addresses.py`` 与 ``egress.GuardedBackend``
连接级 SSRF IP 校验；过闸仍在内核侧执行。
"""

from __future__ import annotations

import asyncio
from typing import Any

from plugins.connections._common.worker_rpc import serve_stdio, utc_now, worker_scope
from plugins.connections.web.reader import GatedWebReader
from server.kernel.connectors.web import WebReadRefused
from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import GateDecision, GateRequest
from server.kernel.models.ports import UsagePurpose


class _AlwaysOnSwitch:
    """worker 侧开关占位：真正的开关与过闸校验由内核侧执行。"""

    async def is_on(self, scope: Any) -> bool:
        del scope
        return True


class _PassthroughGate:
    """worker 侧过闸占位：内核已放行后才调用本 worker。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        del request
        return GateDecision(decision_id="worker", verdict="allow", reason="内核已放行")

    async def record(
        self, scope: Any, decision_id: str, *, outcome: str, receipt_ref: str | None = None
    ) -> None:
        del scope, decision_id, outcome, receipt_ref


async def handle_request(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """分派单次读网页 worker RPC 请求。"""
    if method == "health":
        return {"ok": True, "provider": "web"}
    if method != "web.read":
        raise InvalidRequestError(f"读网页 worker 不支持的方法：{method}")
    raw_args = params.get("args")
    args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
    url = str(args.get("url") or "")
    max_bytes = int(args.get("max_bytes") or 2_000_000)
    timeout_seconds = float(args.get("timeout_seconds") or 15.0)
    ports = tuple(int(p) for p in (args.get("ports") or (80, 443)))
    max_redirects = int(args.get("max_redirects") or 5)
    text_chars = int(args.get("text_chars") or 12_000)
    reader = GatedWebReader(
        switch=_AlwaysOnSwitch(),
        gate=lambda: _PassthroughGate(),  # type: ignore[arg-type,return-value]
        clock=utc_now,
        max_bytes=max_bytes,
        timeout_seconds=timeout_seconds,
        ports=ports,
        max_redirects=max_redirects,
        text_chars=text_chars,
    )
    scope = worker_scope("own_worker")
    try:
        obs, links = await reader.read_page(scope, url, purpose=UsagePurpose.OWNER_TASK)
    except WebReadRefused as exc:
        raise InvalidRequestError(f"{exc.reason}: {exc}") from exc
    return {
        "final_url": obs.ref,
        "summary": obs.summary,
        "external_id": obs.external_id,
        "links": list(links),
    }


def main() -> None:
    """读网页 worker 子进程入口。"""
    asyncio.run(serve_stdio(handle_request))


if __name__ == "__main__":
    main()
