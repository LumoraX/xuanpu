"""读网页的地址判定（设计稿第 5.4 节第 1 步与「要拒的地址段」表）：只看网址与 IP，不出网。

两件事：

- ``refused_ip``：一个 IP 该不该拒。先查本模块的表（设计稿的表全部段，另补两段 IPv4 兼容与 SIIT
  写法），再要求 ``ip.is_global`` 为真，两者都过才放行——``is_global`` 的含义随 Python 版本变，以本表
  为准。IPv4 映射（``::ffff:0:0/96``）、NAT64（``64:ff9b::/96``）、6to4（``2002::/16``，第 17–48 位）
  取出嵌入的 IPv4，按那个 IPv4 判。带 zone 的 IPv6（``fe80::1%eth0``）一律拒。
- ``check_url``：协议、用户口令、端口、主机名与字面地址的检查。主机先规范化（NFKC 再转 IDNA、小写、
  去末尾的点；``_normalize_host``），之后的字面地址与主机名规则都对规范化后的主机判——全角的
  ``ｍｅｔａｄａｔａ.google.ｉｎｔｅｒｎａｌ``、``１２７．０．０．１`` 与半角写法同样被拒。主机名是本机、局域网、云元数据名或
  不含点的单段名 → ``private_address``（不解析）；字面地址按 ``inet_aton`` 的写法自己解析（``127.1``、
  ``2130706433``、``0x7f000001``、``0177.0.0.1`` 都是 127.0.0.1），当场判。

现成方案为何不行（红线 6）见设计稿第 5.4 节末段：``advocate`` 只支持 ``requests``、多年没维护；
``server/kernel/models/providers.py::_judge`` 带「自托管放行私网」开关、抛别的异常，这里另写一份不带开关的。
"""

from __future__ import annotations

import re
import unicodedata
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from server.kernel.connectors.web import WebReadRefused

if TYPE_CHECKING:
    from urllib.parse import SplitResult

_V4_REFUSED = tuple(IPv4Network(n) for n in (
    "0.0.0.0/8",            # 本网络；Linux 上连 0.0.0.0 就是本机
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # 私网
    "100.64.0.0/10",        # 运营商级 NAT；含阿里云元数据 100.100.100.200
    "127.0.0.0/8",          # 回环
    "169.254.0.0/16",       # 链路本地；AWS/GCP/Azure/Oracle 元数据、ECS 凭据
    "192.0.0.0/24", "192.0.2.0/24", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "192.88.99.0/24",  # 协议保留、文档、测试、旧 6to4 中继
    "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",  # 组播、保留、广播
))
"""要拒的 IPv4 段（设计稿第 5.4 节表）。"""

_V6_REFUSED = tuple(IPv6Network(n) for n in (
    "::/128", "::1/128",    # 未指定、回环
    "::/96",                # 已废弃的 IPv4 兼容写法（::7f00:1 即 127.0.0.1）；表外补的，is_global 放它过
    "::ffff:0:0:0/96",      # SIIT 的 IPv4 转换写法；表外补的
    "64:ff9b:1::/48", "2001::/32", "2001:db8::/32", "100::/64",  # 本地 NAT64、Teredo、文档、丢弃
    "fc00::/7",             # 唯一本地；含 AWS IPv6 元数据 fd00:ec2::254
    "fe80::/10", "fec0::/10", "ff00::/8",  # 链路本地、旧站点本地、组播
))
"""要拒的 IPv6 段（设计稿第 5.4 节表；嵌入 IPv4 的三段在 ``_embedded_v4`` 里另判）。"""

_NAT64 = IPv6Network("64:ff9b::/96")
_SIX_TO_FOUR = IPv6Network("2002::/16")

_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
"""主机名以这些结尾的不用解析就拒。"""

_PRIVATE_NAMES = frozenset({"localhost", "metadata.google.internal"})
"""不用解析就拒的完整主机名（单段名另有规则）。"""

_NUMERIC_PART = re.compile(r"^(0x[0-9a-f]*|[0-9]+)$")
"""``inet_aton`` 写法里的一段：十六进制、八进制（0 开头）或十进制。"""

_FORBIDDEN_CHARS = re.compile(r"[\x00-\x20\x7f\\]")
"""网址里不该出现的字符：控制字符、空白、反斜杠（各家解析不一致，一律当坏网址）。"""


def _embedded_v4(ip: IPv6Address) -> IPv4Address | None:
    """IPv4 映射、NAT64、6to4 三种写法取出嵌入的 IPv4；不是这三种交回 ``None``。"""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _SIX_TO_FOUR:
        # 6to4：2002:AABB:CCDD::/48，第 17–48 位是 IPv4
        return IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    return None


def refused_ip(ip: IPv4Address | IPv6Address) -> bool:
    """这个地址该不该拒：先查表，再要求 ``is_global``；嵌入 IPv4 的写法按嵌入的 IPv4 判。"""
    if isinstance(ip, IPv6Address):
        if ip.scope_id is not None:
            return True  # 带 zone 的地址只在本机某块网卡上有意义
        embedded = _embedded_v4(ip)
        if embedded is not None:
            return refused_ip(embedded)
        if any(ip in net for net in _V6_REFUSED):
            return True
        return not ip.is_global
    if any(ip in net for net in _V4_REFUSED):
        return True
    return not ip.is_global


def parse_ip_text(text: str) -> IPv4Address | IPv6Address:
    """把解析器交回的地址文本变成地址对象；认不出抛 ``ValueError``（调用方按拒处理）。"""
    return ip_address(text)


def _inet_aton(host: str) -> IPv4Address | None:
    """按 ``inet_aton`` 的写法解析 IPv4：1–4 段，每段十进制、八进制或十六进制。

    最后一段是数字写法（WHATWG 网址规范把这种主机当 IPv4）却解析不出合法地址的，抛
    ``WebReadRefused("scheme")``；最后一段不是数字写法的交回 ``None``（是普通主机名）。
    """
    parts = host.split(".")
    if not _NUMERIC_PART.match(parts[-1]):
        return None
    if len(parts) > 4 or not all(_NUMERIC_PART.match(p) for p in parts):
        raise WebReadRefused("scheme", message="网址里的 IPv4 地址写法不对")
    values = [_part_value(p) for p in parts]
    # 前面每段占 8 位，最后一段占剩下的位数
    last_bits = 8 * (5 - len(values))
    if any(v > 0xFF for v in values[:-1]) or values[-1] >= 1 << last_bits:
        raise WebReadRefused("scheme", message="网址里的 IPv4 地址越界")
    number = values[-1]
    for index, value in enumerate(values[:-1]):
        number |= value << (24 - 8 * index)
    return IPv4Address(number)


def _part_value(part: str) -> int:
    """一段数字写法的值：``0x`` 开头十六进制、``0`` 开头八进制、其余十进制。"""
    if part.startswith("0x"):
        return int(part[2:] or "0", 16)
    if len(part) > 1 and part.startswith("0"):
        if not set(part) <= set("01234567"):
            raise WebReadRefused("scheme", message="网址里的八进制地址写法不对")
        return int(part, 8)
    return int(part)


def literal_ip(host: str) -> IPv4Address | IPv6Address | None:
    """主机是字面地址就交回地址（IPv6 可带 zone）；是普通主机名交回 ``None``。"""
    if ":" in host:
        try:
            return ip_address(host.replace("%25", "%", 1))
        except ValueError as exc:
            raise WebReadRefused("scheme", message="网址里的 IPv6 地址写法不对") from exc
    return _inet_aton(host)


def _normalize_host(host: str) -> str:
    """把网址里的主机规范成连接时真正用的写法：IPv6 字面地址原样；其余 NFKC 后转 IDNA、小写、去末尾的点。

    主机名规则必须对这个结果判：全角、兼容字符在 NFKC / IDNA 之后才变成 ``localhost`` 之类的名字。
    写法转不成 IDNA（空段、段太长、禁用字符）→ ``scheme``。
    """
    if ":" in host:
        return host
    try:
        ascii_host = unicodedata.normalize("NFKC", host.rstrip(".")).encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise WebReadRefused("scheme", message="网址的主机名写法不对") from exc
    return ascii_host.casefold().rstrip(".")


def _check_hostname(host: str) -> None:
    """主机名规则（``host`` 已规范化）：本机、局域网、云元数据名与单段名一律 ``private_address``（不解析）。"""
    if host in _PRIVATE_NAMES or host.endswith(_PRIVATE_SUFFIXES) or "." not in host:
        raise WebReadRefused("private_address")


def check_url(url: str, *, ports: tuple[int, ...]) -> SplitResult:
    """检查网址（不出网）：只认 http/https、不带用户口令、端口在 ``ports`` 里，主机不是内网。

    Returns:
        拆好的网址。

    Raises:
        WebReadRefused: ``scheme``（协议、用户口令、端口、写法不对）或 ``private_address``。
    """
    if _FORBIDDEN_CHARS.search(url):
        raise WebReadRefused("scheme", message="网址里有不该有的字符")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise WebReadRefused("scheme", message="网址写法不对") from exc
    if parts.scheme.casefold() not in ("http", "https"):
        raise WebReadRefused("scheme")
    if "@" in parts.netloc or parts.username is not None:
        raise WebReadRefused("scheme", message="网址不能带用户名口令")
    raw_host = (parts.hostname or "").rstrip(".")
    if not raw_host:
        raise WebReadRefused("scheme", message="网址没有主机")
    host = _normalize_host(raw_host)
    if not host:
        raise WebReadRefused("scheme", message="网址没有主机")
    # 先判主机（本机、内网的网址不论端口都是 private_address），再判端口
    ip = literal_ip(host)
    if ip is None:
        _check_hostname(host)
    elif refused_ip(ip):
        raise WebReadRefused("private_address")
    effective = port if port is not None else (443 if parts.scheme.casefold() == "https" else 80)
    if effective not in ports:
        raise WebReadRefused("scheme", message=f"端口 {effective} 不在允许的端口里")
    return parts


def host_of(parts: SplitResult) -> str:
    """连接用的主机：规范化（NFKC、IDNA、小写、去末尾的点）；字面 IPv4 的各种写法统一成点分十进制。"""
    host = _normalize_host((parts.hostname or "").rstrip("."))
    ip = literal_ip(host)
    return str(ip) if ip is not None else host
