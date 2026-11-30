"""出口白名单：插件的所有 HTTP 都经它，只放 ``https`` 与写死的主机。"""

from __future__ import annotations

import httpx

from server.kernel.errors import PermissionDeniedError


class EgressBlocked(PermissionDeniedError):
    """请求的地址不在出口白名单里（或不是 ``https``）。"""

    code = "egress_blocked"


class AllowlistTransport(httpx.AsyncBaseTransport):
    """只放行白名单主机的 ``https`` 请求；其余在发出前就拒绝。"""

    def __init__(self, hosts: frozenset[str],
                 inner: httpx.AsyncBaseTransport | None = None) -> None:
        """``inner`` 缺省是真实的 httpx 传输；测试传 ``MockTransport``。"""
        self._hosts = frozenset(h.lower() for h in hosts)
        self._inner: httpx.AsyncBaseTransport = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """检查协议与主机，通过才交给内层。"""
        host = request.url.host.lower()
        if request.url.scheme != "https" or host not in self._hosts:
            raise EgressBlocked(f"出口不允许：{request.url.scheme}://{host}")
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        """关内层传输。"""
        await self._inner.aclose()


def make_client(hosts: frozenset[str], *, timeout: float,
                transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    """造带出口白名单的客户端；不跟随重定向（跳到白名单外也会被拒，这里直接不跟）。"""
    return httpx.AsyncClient(transport=AllowlistTransport(hosts, transport), timeout=timeout,
                             follow_redirects=False)
