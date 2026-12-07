"""联网搜索（Brave Search API）进程外连接器 worker（M2；stdio JSON-RPC 2.0）。"""

from __future__ import annotations

import asyncio
from typing import Any

from plugins.connections._common.worker_rpc import (
    build_worker_http,
    dump_observation,
    serve_stdio,
    utc_now,
    worker_scope,
)
from plugins.connections.search.sources import BRAVE_HOSTS, KeyWebSearch
from server.kernel.errors import InvalidRequestError
from server.kernel.models.ports import UsagePurpose


async def handle_request(method: str, params: dict[str, Any]) -> dict[str, Any]:
    """分派单次搜索 worker RPC 请求；API 密钥仅在本次调用中局部使用。"""
    if method == "health":
        return {"ok": True, "provider": "search"}
    if method != "search.query":
        raise InvalidRequestError(f"搜索 worker 不支持的方法：{method}")
    raw_args = params.get("args")
    args: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
    raw_auth = params.get("auth")
    auth: dict[str, Any] = raw_auth if isinstance(raw_auth, dict) else {}
    api_key = str(auth.get("api_key") or "")
    base_url = params.get("base_url_override")
    scope = worker_scope(str(auth.get("owner_id") or "own_worker"))

    async def _one_shot_key(_: Any) -> str:
        return api_key

    purpose_raw = str(args.get("purpose") or UsagePurpose.OWNER_TASK.value)
    purpose = UsagePurpose(purpose_raw)
    async with build_worker_http(BRAVE_HOSTS, base_url_override=base_url) as http:
        searcher = KeyWebSearch(http, _one_shot_key, clock=utc_now)
        obs = await searcher.search(scope, str(args["query"]), purpose=purpose)
    return {"items": [dump_observation(item) for item in obs]}


def main() -> None:
    """搜索 worker 子进程入口。"""
    asyncio.run(serve_stdio(handle_request))


if __name__ == "__main__":
    main()
