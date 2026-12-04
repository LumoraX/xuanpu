"""读网页的端口（契约稿第 8.1 节，真实现归 N7）。

规则：

- **读网页挂在主人的搜索连接上**：每次读最先问 ``SearchSwitch.is_on(scope)``，为假就抛
  ``WebReadRefused("off")``，不过闸、不出网、不留痕；
- 之后每次读先过闸（``EffectClass.SEARCH``、``action="web.read"``、``change="none"``、``purpose`` 与
  ``labels`` 原样）；只认 ``http``、``https``；解析出的每个地址（含重定向后的）是内网、回环、链路本地、
  云元数据地址一律 ``private_address``；单页至多 ``MAX_BYTES``、``TIMEOUT_SECONDS``；
- 交回 ``Observation(source="web", kind="page", summary=正文前 SUMMARY_CHARS 字, ref=url,
  label=trust external)``；原文不落库；结果 ``Gate.record``。

``is_private_host`` 只看字面地址（与少数固定的本机、元数据主机名），不查 DNS：真实现还要对解析出的
每个地址、以及每一跳重定向再判一次。
"""

from __future__ import annotations

import ipaddress
from typing import TYPE_CHECKING, Literal, Protocol

from server.kernel.errors import PlatformError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.connectors.sources import Observation
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Label, Scope

WebReadReason = Literal["off", "gate_denied", "scheme", "private_address", "too_large",
                        "timeout", "needs_script", "not_text", "http_error"]
"""读网页被拒的原因。"""

MAX_BYTES = 2_000_000
"""单页至多多少字节。"""

TIMEOUT_SECONDS = 10.0
"""单页至多读多少秒。"""

SUMMARY_CHARS = 8000
"""交回的正文至多多少字。"""

ALLOWED_SCHEMES = frozenset({"http", "https"})
"""只认这两种协议。"""

_PRIVATE_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "metadata",
                                "metadata.google.internal", "instance-data"})
"""不用解析就知道是本机或云元数据的主机名。"""


class WebReader(Protocol):
    """读一个网页，交回外部内容的观测。"""

    async def read(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                   labels: Sequence[Label] | None = None) -> Observation:
        """读 ``url``；被拒抛 ``WebReadRefused``。"""
        ...


class SearchSwitch(Protocol):
    """主人的联网搜索连接开着没有（开工前评审 R6）；读网页挂在它上面。"""

    async def is_on(self, scope: Scope) -> bool:
        """开着交回真；不出网、不过闸。"""
        ...


class WebReadRefused(PlatformError):  # noqa: N818 —— 名字由契约稿定
    """读网页被拒。

    ``status`` 是错误信封的类属性（HTTP 502）；对方网页的状态码放实例属性 ``http_status``
    （只在 ``reason == "http_error"`` 时有）。原稿写的实例属性 ``status`` 与错误信封撞名，
    W3-0 实施中改名（契约稿第 8.1 节）。
    """

    code = "web_read_refused"
    status = 502

    def __init__(self, reason: WebReadReason, *, http_status: int | None = None,
                 message: str | None = None) -> None:
        """记下原因与对方网页的状态码。"""
        suffix = "" if http_status is None else f"，状态码 {http_status}"
        super().__init__(message or f"网页读不了（{reason}{suffix}）")
        self.reason: WebReadReason = reason
        self.http_status = http_status


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """主机名是字面地址就交回地址（含整数写法 ``2852039166``）；否则 ``None``。"""
    text = host.strip("[]")
    if text.isdigit():
        number = int(text)
        return ipaddress.IPv4Address(number) if number < 2**32 else None
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def is_private_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """内网、回环、链路本地（含云元数据 169.254.169.254）、保留、未指定、组播地址都算。"""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
            or ip.is_unspecified or ip.is_multicast or not ip.is_global)


def is_private_host(host: str) -> bool:
    """只按字面判：本机、元数据主机名，或落在内网的字面地址。"""
    name = host.strip().rstrip(".").casefold()
    if not name:
        return True
    if name in _PRIVATE_HOSTNAMES or name.endswith(".localhost"):
        return True
    ip = _literal_ip(name)
    return ip is not None and is_private_address(ip)
