"""假 Brave Search 服务：记下每次请求，按密钥放行，照官方字段名回放。"""

from __future__ import annotations

from typing import Any

import httpx

Json = dict[str, Any]


class FakeBrave:
    """``keys`` 是认的密钥；``status`` 非空时一律回这个状态码（模拟限流、故障）。"""

    def __init__(self, keys: frozenset[str] = frozenset({"brave-key"}),
                 results: list[Json] | None = None) -> None:
        """缺省返回两条结果。"""
        self.keys = keys
        self.status: int | None = None
        self.timeout = False
        self.raw_body: str | None = None
        self.results: list[Json] = results if results is not None else [
            {"title": "北京天气", "url": "https://w.example/bj", "description": "明天晴，" * 80},
            {"title": "Beijing", "url": "https://b.example/x", "description": "sunny"}]
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        """交给 ``httpx.MockTransport``。"""
        self.requests.append(request)
        if self.timeout:
            raise httpx.ReadTimeout("慢", request=request)
        if self.status is not None:
            return httpx.Response(self.status, json={})
        if self.raw_body is not None:
            return httpx.Response(200, text=self.raw_body)
        if request.headers.get("X-Subscription-Token") not in self.keys:
            return httpx.Response(401, json={"error": "bad key"})
        return httpx.Response(200, json={"web": {"results": self.results}})
