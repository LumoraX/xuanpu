"""读网页的出口（设计稿第 5.4 节第 3 步）：连接时解析一次、全部地址过表、直接连核过的 IP。

``GuardedBackend`` 是 ``httpcore.AsyncNetworkBackend``：``httpcore.AsyncConnectionPool`` 每开一条连接都
调它的 ``connect_tcp(host, port)``。这里用注入的解析器解析一次，**全部**地址都要过
``refused_ip``，否则 ``WebReadRefused("private_address")``；然后让内层后端直接连第一个地址（已核过的
IP），检查与连接用的是同一次解析的结果，DNS 重绑定没有缝。

TLS：httpcore（1.0.x，``_async/connection.py::_connect``）在 ``connect_tcp`` 交回的流上调
``start_tls(server_hostname=sni_hostname or origin.host)``；``origin.host`` 是网址里的主机名，不是这里
替换进去的 IP。所以 SNI 与证书校验仍用主机名，本层只替换实际连接的地址。
"""

from __future__ import annotations

import socket
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import anyio
import httpcore

from plugins.connections.web.addresses import parse_ip_text, refused_ip
from server.kernel.connectors.web import WebReadRefused

if TYPE_CHECKING:
    from collections.abc import Iterable

Resolver = Callable[[str, int], Awaitable[list[str]]]
"""解析器：主机名与端口 → 地址文本列表。"""


async def system_resolve(host: str, port: int) -> list[str]:
    """缺省解析器：``anyio.getaddrinfo``（在工作线程里跑系统解析，可取消）。"""
    infos = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


class GuardedBackend(httpcore.AsyncNetworkBackend):
    """连接前核地址的网络后端；``.connected`` 记下每次连接的 ``(主机名, 实际连的 IP)``。"""

    def __init__(self, *, resolver: Resolver | None = None,
                 inner: httpcore.AsyncNetworkBackend | None = None) -> None:
        """``resolver`` 缺省用系统解析，``inner`` 缺省 ``httpcore.AnyIOBackend()``。"""
        self._resolve: Resolver = resolver or system_resolve
        self._inner = inner or httpcore.AnyIOBackend()
        self.connected: list[tuple[str, str]] = []

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                          local_address: str | None = None,
                          socket_options: Iterable[Any] | None = None,
                          ) -> httpcore.AsyncNetworkStream:
        """解析一次、全部地址过表，直接连第一个核过的 IP。

        Raises:
            WebReadRefused: 任何一个地址落在要拒的段、或地址认不出 → ``private_address``；
                解析不出地址 → ``http_error``（没有状态码）。
        """
        ip = await self._vetted_ip(host, port)
        self.connected.append((host, ip))
        return await self._inner.connect_tcp(ip, port, timeout=timeout,
                                             local_address=local_address,
                                             socket_options=socket_options)

    async def _vetted_ip(self, host: str, port: int) -> str:
        """解析并核过全部地址，交回要连的那个。"""
        try:
            texts = await self._resolve(host, port)
        except OSError as exc:
            raise WebReadRefused("http_error", message="网址的主机名解析不出地址") from exc
        if not texts:
            raise WebReadRefused("http_error", message="网址的主机名解析不出地址")
        for text in texts:
            try:
                ip = parse_ip_text(text)
            except ValueError as exc:
                raise WebReadRefused("private_address",
                                     message="解析出认不出的地址") from exc
            if refused_ip(ip):
                raise WebReadRefused("private_address")
        return str(parse_ip_text(texts[0]))

    async def connect_unix_socket(self, path: str, timeout: float | None = None,
                                  socket_options: Iterable[Any] | None = None,
                                  ) -> httpcore.AsyncNetworkStream:
        """读网页从不走本机套接字：一律拒。"""
        raise WebReadRefused("private_address", message="读网页不走本机套接字")

    async def sleep(self, seconds: float) -> None:
        """交给内层后端。"""
        await self._inner.sleep(seconds)
