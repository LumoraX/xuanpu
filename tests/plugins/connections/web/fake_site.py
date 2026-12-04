"""读网页测试用的假网络：假解析器、假网络后端与按 Host+路径回原始 HTTP/1.1 字节的假网站。

沙盒里不能监听本机端口、也不许真实出网，所以全部在 ``httpcore.AsyncNetworkBackend`` 这一层假掉：
``FakeNetwork.connect_tcp`` 记下实际连的地址；流收齐一个请求头就按 ``Host`` 与目标查 ``FakeSite``，
把回应头与正文分开几次 ``read`` 交出去（头一次、正文一块一次），并数交出去的正文字节。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import anyio
import httpcore

if TYPE_CHECKING:
    import ssl
    from collections.abc import Callable, Iterable, Iterator, Mapping

PUBLIC_IP = "93.184.215.14"


@dataclass
class Reply:
    """假网站的一个回应。

    Attributes:
        status: 状态码。
        headers: 回应头（不含自动加的 ``Content-Length`` / ``Transfer-Encoding``）。
        body: 正文分块；可以是惰性的迭代器（大正文不用先造出来）。
        chunked: 用分块传输编码，不给 ``Content-Length``。
        content_length: 给了就照写这个 ``Content-Length``（不管正文多长）。
        delay: 回应头之前等多少秒。
        chunk_delay: 每块正文之前等多少秒。
        close: 回完关连接（``Connection: close``）。
    """

    status: int = 200
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: Iterable[bytes] = ()
    chunked: bool = False
    content_length: int | None = None
    delay: float = 0.0
    chunk_delay: float = 0.0
    close: bool = False


def page(text: str, *, content_type: str = "text/plain; charset=utf-8", **kw: Any) -> Reply:
    """一个 200 回应。"""
    return Reply(headers=[("Content-Type", content_type)], body=[text.encode()], **kw)


def redirect(location: str, *, status: int = 302, close: bool = False) -> Reply:
    """一个重定向回应。"""
    return Reply(status=status, headers=[("Location", location)], close=close)


@dataclass
class FakeSite:
    """按 ``(Host, 目标)`` 回应；查不到回 404。``requests`` 记下每个请求的头。"""

    routes: dict[tuple[str, str], Reply | Callable[[], Reply]] = field(default_factory=dict)
    requests: list[list[tuple[str, str]]] = field(default_factory=list)

    def add(self, url_host: str, target: str, reply: Reply | Callable[[], Reply]) -> None:
        """登记一个回应。"""
        self.routes[(url_host, target)] = reply

    def answer(self, host: str, target: str) -> Reply:
        """查回应。"""
        found = self.routes.get((host, target))
        if found is None:
            return Reply(status=404, headers=[("Content-Type", "text/plain")], body=[b"nope"])
        return found() if callable(found) else found


class FakeResolver:
    """假解析器：主机名 → 地址列表（或依次交回的几组）；记下每次解析。"""

    def __init__(self, table: Mapping[str, list[str] | list[list[str]]] | None = None) -> None:
        """缺省把 example.com 解析成公网地址。"""
        self.table: dict[str, Any] = {"example.com": [PUBLIC_IP], **(table or {})}
        self.calls: list[str] = []
        self._seen: dict[str, int] = {}

    async def __call__(self, host: str, port: int) -> list[str]:
        """按表解析；给的是几组时第 n 次交回第 n 组（用完停在最后一组）。"""
        self.calls.append(host)
        entry = self.table.get(host)
        if entry is None:
            raise OSError(f"假解析器不认识 {host}")
        if entry and isinstance(entry[0], list):
            n = self._seen.get(host, 0)
            self._seen[host] = n + 1
            return list(entry[min(n, len(entry) - 1)])
        return list(entry)


class FakeNetwork(httpcore.AsyncNetworkBackend):
    """假网络后端：``connects`` 记下 ``(地址, 端口)``，``tls_names`` 记下 TLS 的主机名。"""

    def __init__(self, site: FakeSite) -> None:
        """接在一个假网站上。"""
        self.site = site
        self.connects: list[tuple[str, int]] = []
        self.tls_names: list[str | None] = []
        self.body_bytes_sent = 0

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                          local_address: str | None = None,
                          socket_options: Iterable[Any] | None = None,
                          ) -> httpcore.AsyncNetworkStream:
        """记下连的地址，交回一条假流。"""
        self.connects.append((host, port))
        return FakeStream(self)

    async def sleep(self, seconds: float) -> None:
        """真睡。"""
        await anyio.sleep(seconds)


class FakeStream(httpcore.AsyncNetworkStream):
    """一条假连接：收请求、交回应。"""

    def __init__(self, network: FakeNetwork) -> None:
        """空缓冲。"""
        self._net = network
        self._inbox = b""
        self._out: Iterator[tuple[float, bytes, bool]] | None = None
        self._closed = False

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        """收请求；收齐一个请求头就备好回应。"""
        self._inbox += buffer
        if b"\r\n\r\n" in self._inbox:
            head, _, self._inbox = self._inbox.partition(b"\r\n\r\n")
            self._out = self._respond(head)

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        """交出下一段回应；没有了就是对方关了连接。"""
        while self._out is not None:
            try:
                delay, data, is_body = next(self._out)
            except StopIteration:
                self._out = None
                break
            if delay:
                await anyio.sleep(delay)
            if is_body:
                self._net.body_bytes_sent += len(data)
            if data:
                return data
        return b""

    def _respond(self, head: bytes) -> Iterator[tuple[float, bytes, bool]]:
        """按请求头查回应，逐段交出 ``(先等多久, 字节, 是不是正文)``。"""
        lines = head.decode("latin-1").split("\r\n")
        target = lines[0].split(" ")[1]
        headers = [(k.strip(), v.strip()) for k, _, v in (ln.partition(":") for ln in lines[1:])]
        self._net.site.requests.append(headers)
        host = next(v for k, v in headers if k.lower() == "host")
        reply = self._net.site.answer(host, target)
        yield reply.delay, _head(reply), False
        for chunk in reply.body:
            data = f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n" if reply.chunked else chunk
            yield reply.chunk_delay, data, True
        if reply.chunked:
            yield 0.0, b"0\r\n\r\n", False
        if reply.close:
            self._closed = True

    async def aclose(self) -> None:
        """关。"""
        self._out = None

    async def start_tls(self, ssl_context: ssl.SSLContext, server_hostname: str | None = None,
                        timeout: float | None = None) -> httpcore.AsyncNetworkStream:
        """假 TLS：只记下主机名。"""
        self._net.tls_names.append(server_hostname)
        return self

    def get_extra_info(self, info: str) -> Any:
        """没有额外信息。"""
        return None


def _head(reply: Reply) -> bytes:
    """拼回应头。"""
    headers = list(reply.headers)
    if reply.chunked:
        headers.append(("Transfer-Encoding", "chunked"))
    elif reply.content_length is not None:
        headers.append(("Content-Length", str(reply.content_length)))
    else:
        body = list(reply.body)
        reply.body = body
        headers.append(("Content-Length", str(sum(len(b) for b in body))))
    if reply.close:
        headers.append(("Connection", "close"))
    lines = [f"HTTP/1.1 {reply.status} X"] + [f"{k}: {v}" for k, v in headers]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
