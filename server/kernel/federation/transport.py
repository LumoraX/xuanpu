"""互联传输层：同机 ``LoopbackTransport``、跨机 ``HttpsTransport``（含 SSRF 防护）与路由器。

红线 2 / ADR 0032 第 8 条：
- 同机传输（``LoopbackTransport``）同样将信封序列化成 UTF-8 JSON 字节再交接收方收件箱验签，
  不传内存对象、不跨 ``owner_id`` 读库；
- 跨机传输（``HttpsTransport``）在连接时解析 DNS 并校验全部 IP，拒绝回环、私网、链路本地、
  云元数据与非全球单播地址，并禁用重定向；仅在配置 ``allow_http_loopback_only=True`` 时放行
  ``http://127.0.0.1:<port>``（本机多进程测试用）。
"""

from __future__ import annotations

import json
import re
import socket
import unicodedata
from collections.abc import Awaitable, Callable
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import SplitResult, urlsplit

import anyio
import httpx

from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from server.kernel.federation import wire
from server.kernel.federation.ports import (
    BindingInactive,
    FederationEnvelope,
    FederationSignatureInvalid,
    InviteExpired,
    ReplayDetected,
)
from server.kernel.federation.store import (
    FederationDeliveryError,
    FederationEndpointRefused,
    InviteConsumed,
)
from server.kernel.scope import OwnerId

if TYPE_CHECKING:
    from server.kernel.federation.identity_service import VaultFederationIdentity

_V4_REFUSED = tuple(IPv4Network(net) for net in (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",        # 运营商级 NAT（含阿里云元数据 100.100.100.200）
    "127.0.0.0/8",
    "169.254.0.0/16",       # 链路本地（AWS/GCP/Azure 云元数据）
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "192.88.99.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "224.0.0.0/4",
    "240.0.0.0/4",
    "255.255.255.255/32",
))
"""拒绝连接的 IPv4 网段。"""

_V6_REFUSED = tuple(IPv6Network(net) for net in (
    "::/128",
    "::1/128",
    "::/96",
    "::ffff:0:0:0/96",
    "64:ff9b:1::/48",
    "100::/64",
    "2001::/32",
    "2001:db8::/32",
    "fc00::/7",             # IPv6 ULA（含 AWS IPv6 元数据 fd00:ec2::254）
    "fe80::/10",            # 链路本地
    "fec0::/10",
    "ff00::/8",
))
"""拒绝连接的 IPv6 网段。"""

_NAT64 = IPv6Network("64:ff9b::/96")
_SIX_TO_FOUR = IPv6Network("2002::/16")
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_PRIVATE_NAMES = frozenset({"localhost", "metadata.google.internal"})
_FORBIDDEN_CHARS = re.compile(r"[\x00-\x20\x7f\\]")
_LOOPBACK_SCHEME = "loopback://"

DnsResolver = Callable[[str, int], Awaitable[list[str]]]
"""连接时 DNS 解析器接口：给定主机名与端口，返回 IP 文本列表。"""

InboxRawDispatcher = Callable[[bytes, OwnerId | None], Awaitable[str]]
"""收件箱原始 JSON 字节入口：``(raw_json_bytes, expected_owner_id) -> envelope_id``。"""


class PeerTransport(Protocol):
    """把一封已签名信封投递到目标端点的传输协议。"""

    async def deliver(self, endpoint: str, envelope: FederationEnvelope) -> str:
        """序列化并投递信封，成功交回远端受理的 ``envelope_id``。"""
        ...


def is_refused_ip(ip: IPv4Address | IPv6Address) -> bool:
    """该 IP 是否属于私网、回环、链路本地、云元数据或非全球单播地址。"""
    if isinstance(ip, IPv6Address):
        if ip.scope_id is not None:
            return True
        embedded = _embedded_v4(ip)
        if embedded is not None:
            return is_refused_ip(embedded)
        if any(ip in net for net in _V6_REFUSED):
            return True
        return not ip.is_global
    if any(ip in net for net in _V4_REFUSED):
        return True
    return not ip.is_global


def _embedded_v4(ip: IPv6Address) -> IPv4Address | None:
    """提取 IPv4 映射、NAT64 或 6to4 中嵌入的 IPv4 地址。"""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _SIX_TO_FOUR:
        return IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    return None


def _normalize_host(raw: str) -> str:
    """把主机名规范成小写 IDNA ASCII（IPv6 字面地址原样保留）。"""
    if ":" in raw:
        return raw.casefold()
    try:
        ascii_host = unicodedata.normalize("NFKC", raw.rstrip(".")).encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise FederationEndpointRefused(f"互联地址主机名不合法：{exc}") from exc
    return ascii_host.casefold().rstrip(".")


def _parse_literal_ip(host: str) -> IPv4Address | IPv6Address | None:
    """尝试把主机解析成字面 IP；普通域名交回 ``None``。"""
    cleaned = host.replace("%25", "%", 1) if ":" in host else host
    try:
        return ip_address(cleaned)
    except ValueError:
        return None


async def _system_resolve(host: str, port: int) -> list[str]:
    """用系统解析器在工作线程做 DNS 查询，不阻塞事件循环。"""
    def _lookup() -> list[str]:
        """同步 ``getaddrinfo`` 查询并提取 IP 字符串。"""
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        return [str(info[4][0]) for info in infos]

    try:
        return await anyio.to_thread.run_sync(_lookup)
    except OSError as exc:
        raise FederationDeliveryError(f"远端域名解析失败：{host}") from exc


async def check_federation_endpoint(
    endpoint: str,
    *,
    allow_http_loopback_only: bool,
    resolver: DnsResolver | None = None,
) -> SplitResult:
    """校验远端互联地址及连接时解析到的全部 IP，拒绝 SSRF 内网/回环/元数据地址。"""
    if not endpoint or _FORBIDDEN_CHARS.search(endpoint):
        raise FederationEndpointRefused("互联地址包含非法字符")
    try:
        parts = urlsplit(endpoint)
        port = parts.port
    except ValueError as exc:
        raise FederationEndpointRefused("互联地址格式不合法") from exc
    if "@" in parts.netloc or parts.username is not None:
        raise FederationEndpointRefused("互联地址不允许携带用户名或口令")
    scheme = parts.scheme.casefold()
    raw_host = (parts.hostname or "").rstrip(".")
    if not raw_host:
        raise FederationEndpointRefused("互联地址缺少主机名")
    host = _normalize_host(raw_host)
    if scheme == "http":
        if allow_http_loopback_only and host == "127.0.0.1" and port is not None:
            return parts
        raise FederationEndpointRefused("跨机互联必须使用 https://（仅本机测试允许 127.0.0.1 明文）")
    if scheme != "https":
        raise FederationEndpointRefused(f"不支持的互联协议：{scheme!r}")
    effective_port = port if port is not None else 443
    await _check_public_host(host, effective_port, resolver=resolver or _system_resolve)
    return parts


async def _check_public_host(host: str, port: int, *, resolver: DnsResolver) -> None:
    """校验主机本身及其 DNS 解析结果均为可公开路由地址。"""
    literal = _parse_literal_ip(host)
    if literal is not None:
        if is_refused_ip(literal):
            raise FederationEndpointRefused(f"拒绝连接内网或保留地址：{host}")
        return
    if host in _PRIVATE_NAMES or host.endswith(_PRIVATE_SUFFIXES) or "." not in host:
        raise FederationEndpointRefused(f"拒绝连接内网或本机域名：{host}")
    ips = await resolver(host, port)
    if not ips:
        raise FederationDeliveryError(f"域名未解析到可用地址：{host}")
    for text in ips:
        try:
            parsed = ip_address(text)
        except ValueError as exc:
            raise FederationEndpointRefused(f"域名解析到非法地址：{text}") from exc
        if is_refused_ip(parsed):
            raise FederationEndpointRefused(f"域名 {host} 解析到被拒绝的内网或保留地址")


def _encode_envelope_bytes(envelope: FederationEnvelope) -> bytes:
    """将信封编码为 UTF-8 JSON 字节（同机与跨机共用同一线缆格式）。"""
    return json.dumps(wire.envelope_to_wire(envelope), ensure_ascii=False).encode("utf-8")


def _error_from_response(response: httpx.Response) -> Exception:
    """将远端收件箱的 HTTP 错误响应还原为对应的领域异常或可重试传输异常。"""
    status = response.status_code
    if status >= 500 or status == 429:
        return FederationDeliveryError(f"远端收件箱暂不可用（HTTP {status}）")
    code = ""
    message = f"远端拒绝了互联信封（HTTP {status}）"
    try:
        body = response.json()
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            code = str(body["error"].get("code") or "")
            message = str(body["error"].get("message") or message)
    except ValueError:
        pass
    mapping: dict[str, type[Exception]] = {
        "federation_signature_invalid": FederationSignatureInvalid,
        "federation_replay": ReplayDetected,
        "replay_detected": ReplayDetected,
        "invite_expired": InviteExpired,
        "invite_consumed": InviteConsumed,
        "binding_inactive": BindingInactive,
        "conflict": ConflictError,
        "not_found": NotFoundError,
    }
    exc_cls = mapping.get(code)
    if exc_cls is not None:
        return exc_cls(message)
    if status == 401:
        return FederationSignatureInvalid(message)
    if status == 403:
        return BindingInactive(message)
    if status == 409:
        return ConflictError(message)
    return InvalidRequestError(message)


class LoopbackTransport:
    """同机零后门传输：序列化为 JSON 字节后交给接收方 ``VerifiedInbox.receive_raw``。"""

    def __init__(
        self,
        inbox_raw: InboxRawDispatcher,
        *,
        on_wire: Callable[[bytes], None] | None = None,
    ) -> None:
        """注入接收方原始字节收件箱入口；``on_wire`` 供测试核对每封信确经 JSON 序列化。"""
        self._inbox_raw = inbox_raw
        self._on_wire = on_wire

    async def deliver(self, endpoint: str, envelope: FederationEnvelope) -> str:
        """把信封编码成 JSON 字节并交给同机接收方独立验签落库。"""
        expected: OwnerId | None = None
        if endpoint.startswith(_LOOPBACK_SCHEME):
            raw_owner = endpoint[len(_LOOPBACK_SCHEME):].strip("/")
            if not raw_owner:
                raise FederationEndpointRefused("loopback 端点缺少目标主人 id")
            expected = OwnerId(raw_owner)
        raw = _encode_envelope_bytes(envelope)
        if self._on_wire is not None:
            self._on_wire(raw)
        return await self._inbox_raw(raw, expected)


class HttpsTransport:
    """跨机 HTTPS 传输：先过 SSRF 守卫，再用 ``httpx.AsyncClient`` POST 原始 JSON 字节。"""

    def __init__(
        self,
        *,
        allow_http_loopback_only: bool = True,
        timeout_seconds: float = 10.0,
        resolver: DnsResolver | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """配置 SSRF 开关、超时、可注入 DNS 解析器与可选 ``httpx`` 传输（供 ASGI 端到端测）。"""
        self._allow_http_loopback_only = allow_http_loopback_only
        self._timeout = timeout_seconds
        self._resolver = resolver
        self._http_transport = http_transport
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        """懒建并复用 ``httpx.AsyncClient``，始终禁用自动重定向防 SSRF 绕过。"""
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=False,
                transport=self._http_transport,
            )
        return self._client

    async def aclose(self) -> None:
        """停机时关闭底层 HTTP 连接池。"""
        if self._client is not None:
            client, self._client = self._client, None
            await client.aclose()

    async def deliver(self, endpoint: str, envelope: FederationEnvelope) -> str:
        """校验端点后 POST JSON 字节至远端 ``/v2/federation/inbox``。"""
        await check_federation_endpoint(
            endpoint,
            allow_http_loopback_only=self._allow_http_loopback_only,
            resolver=self._resolver,
        )
        raw = _encode_envelope_bytes(envelope)
        try:
            response = await self._get_client().post(
                endpoint,
                content=raw,
                headers={"Content-Type": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise FederationDeliveryError(f"连接远端收件箱失败：{exc}") from exc
        if 300 <= response.status_code < 400:
            raise FederationEndpointRefused("互联收件箱不允许 HTTP 重定向")
        if 200 <= response.status_code < 300:
            data: Any = response.json()
            if isinstance(data, dict):
                env_id = data.get("envelope_id")
                if isinstance(env_id, str):
                    return env_id
            return envelope.envelope_id
        raise _error_from_response(response)


class RouterTransport:
    """传输路由器：同机 ``loopback://`` 或本机托管主人走 ``LoopbackTransport``，远端走 ``HttpsTransport``。"""

    def __init__(
        self,
        *,
        loopback: LoopbackTransport,
        https: HttpsTransport,
        identity: Callable[[], VaultFederationIdentity] | None = None,
    ) -> None:
        """注入同机与跨机两种传输，以及可选的本机身份查找器。"""
        self._loopback = loopback
        self._https = https
        self._identity = identity

    async def deliver(self, endpoint: str, envelope: FederationEnvelope) -> str:
        """按端点协议及收件方是否在本机，分派给对应的传输实现。"""
        if endpoint.startswith(_LOOPBACK_SCHEME):
            return await self._loopback.deliver(endpoint, envelope)
        if self._identity is not None:
            local_owner = await self._identity().find_owner_by_public_key(envelope.recipient_key)
            if local_owner is not None:
                return await self._loopback.deliver(f"{_LOOPBACK_SCHEME}{local_owner}", envelope)
        return await self._https.deliver(endpoint, envelope)

    async def aclose(self) -> None:
        """关闭底层跨机传输客户端。"""
        await self._https.aclose()


__all__ = [
    "DnsResolver",
    "HttpsTransport",
    "InboxRawDispatcher",
    "LoopbackTransport",
    "PeerTransport",
    "RouterTransport",
    "check_federation_endpoint",
    "is_refused_ip",
]
