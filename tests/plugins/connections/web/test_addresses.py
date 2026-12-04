"""读网页的地址判定（设计稿第 5.4 节「要拒的地址段」表、「另外的用例」七条，Review Focus 第 1 条）。

被拒的用例都断言网络后端的 ``connect_tcp`` 一次没被调（字面地址、主机名规则、解析出的地址），或
连的是核过的那个 IP（重绑定）。
"""

from __future__ import annotations

from ipaddress import ip_address

import pytest

from plugins.connections.web.addresses import check_url, refused_ip
from server.kernel.connectors.web import WebReadRefused
from server.kernel.models.ports import UsagePurpose
from tests.fakes.scope import scope_for
from tests.plugins.connections.web.fake_site import FakeResolver, FakeSite, page, redirect
from tests.plugins.connections.web.rig import make_rig

A = scope_for("own_a")
PORTS = (80, 443)

TABLE_ROWS = [
    "http://0.0.0.0/",                                   # 0.0.0.0/8
    "http://10.0.0.5/",                                  # 10/8、172.16/12、192.168/16
    "http://172.16.0.1/",
    "http://192.168.1.1/",
    "http://100.100.100.200/latest/meta-data/",          # 100.64/10 阿里云元数据
    "http://127.0.0.1/",                                 # 127/8 及各种写法
    "http://127.1/",
    "http://2130706433/",
    "http://0x7f000001/",
    "http://0177.0.0.1/",
    "http://169.254.169.254/latest/meta-data/",          # 169.254/16 元数据
    "http://169.254.170.2/",
    "http://192.0.2.1/",                                 # 协议保留、文档、测试、旧 6to4 中继
    "http://198.18.0.1/",
    "http://192.88.99.1/",
    "http://239.1.1.1/",                                 # 组播、保留、广播
    "http://240.0.0.1/",
    "http://255.255.255.255/",
    "http://[::1]/",                                     # 未指定、回环
    "http://[::]/",
    "http://[::ffff:10.0.0.1]/",                         # IPv4 映射
    "http://[64:ff9b::a9fe:a9fe]/",                      # NAT64 → 169.254.169.254
    "http://[2001:db8::1]/",                             # 本地 NAT64、Teredo、文档、丢弃
    "http://[64:ff9b:1::1]/",
    "http://[2001::1]/",
    "http://[100::1]/",
    "http://[2002:7f00:1::]/",                           # 6to4 → 127.0.0.1
    "http://[fd00:ec2::254]/",                           # 唯一本地（AWS IPv6 元数据）
    "http://[fe80::1%25eth0]/",                          # 链路本地带 zone、旧站点本地、组播
    "http://[fe80::1]/",
    "http://[fec0::1]/",
    "http://[ff02::1]/",
    "http://[::7f00:1]/",                                # 表外补的：IPv4 兼容写法
]


@pytest.mark.parametrize("url", TABLE_ROWS)
async def test_rejects_private_and_metadata_addresses(url: str) -> None:
    """表里每一段：字面地址当场 ``private_address``，不解析、不连接、不过闸。"""
    rig = make_rig()
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, url, purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "private_address"
    assert rig.network.connects == [] and rig.resolver.calls == [] and rig.gate.decisions == {}


async def test_dns_name_resolving_to_private_is_refused() -> None:
    """DNS ``a.test → 10.0.0.5``：连接时核出私网 → ``private_address``，``connect_tcp`` 0 次。"""
    rig = make_rig(resolver=FakeResolver({"a.test": ["10.0.0.5"]}))
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, "http://a.test/", purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "private_address"
    assert rig.resolver.calls == ["a.test"] and rig.network.connects == []
    (record,) = rig.gate.decisions.values()
    assert record.outcome == "failed"


async def test_any_private_address_refuses_whole_name() -> None:
    """另外的用例 1：一个主机名同时解析出 1.2.3.4 与 10.0.0.5 → 整个拒。"""
    rig = make_rig(resolver=FakeResolver({"a.test": ["1.2.3.4", "10.0.0.5"]}))
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, "http://a.test/", purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "private_address" and rig.network.connects == []


async def test_dns_rebinding_connects_vetted_ip_only() -> None:
    """另外的用例 2：第一次解析 1.2.3.4、第二次 127.0.0.1——连的是核过的那个，第二次连接被拒。"""
    site = FakeSite()
    site.add("a.test", "/", redirect("http://a.test/next", close=True))
    site.add("a.test", "/next", page("不该读到"))
    rig = make_rig(site=site, resolver=FakeResolver({"a.test": [["1.2.3.4"], ["127.0.0.1"]]}))
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, "http://a.test/", purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "private_address"
    assert rig.network.connects == [("1.2.3.4", 80)]
    assert rig.resolver.calls == ["a.test", "a.test"]


@pytest.mark.parametrize(("location", "reason"), [
    ("http://127.0.0.1/", "private_address"),            # 另外的用例 3
    ("file:///etc/passwd", "scheme"),                    # 另外的用例 4
    ("gopher://example.com/", "scheme"),                 # 另外的用例 5
    ("https://example.com:6379/", "scheme"),             # 另外的用例 6
])
async def test_redirect_targets_rechecked(location: str, reason: str) -> None:
    """公网页面 302 到内网、非 http(s)、非 80/443 端口：每跳重走网址检查，不发第二次连接。"""
    site = FakeSite()
    site.add("example.com", "/r", redirect(location))
    rig = make_rig(site=site)
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, "https://example.com/r", purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == reason
    assert rig.network.connects == [("93.184.215.14", 443)]


@pytest.mark.parametrize("url", ["http://metadata.google.internal/", "http://localhost/",
                                 "http://LOCALHOST./", "http://a.localhost/", "http://nas.local/",
                                 "http://x.internal/", "http://router.home.arpa/",
                                 "http://intranet/"])
async def test_private_names_refused_without_resolving(url: str) -> None:
    """另外的用例 7 及主机名规则：不解析就 ``private_address``。"""
    rig = make_rig()
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, url, purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "private_address"
    assert rig.resolver.calls == [] and rig.network.connects == []


@pytest.mark.parametrize("url", ["ftp://example.com/", "http://user:pw@example.com/",
                                 "http://user@example.com/", "http://example.com:8080/",
                                 "https://example.com:6379/", "http://example.com /",
                                 "http://exa\\mple.com/", "http://1.2.3.999/",
                                 "http://0x1.0x2.0x3.0x4.5/", "http://08.0.0.1/",
                                 "http://[::1/"])
def test_check_url_scheme(url: str) -> None:
    """协议、用户口令、端口、写坏的地址 → ``scheme``。"""
    with pytest.raises(WebReadRefused) as e:
        check_url(url, ports=PORTS)
    assert e.value.reason == "scheme"


@pytest.mark.parametrize("url", ["https://example.com/a?b=1", "http://example.com:80/",
                                 "http://8.8.8.8/", "http://[2606:4700:4700::1111]/",
                                 "https://例子.中国/"])
def test_check_url_accepts_public(url: str) -> None:
    """公网主机名与字面地址照过。"""
    check_url(url, ports=PORTS)


@pytest.mark.parametrize(("text", "refused"), [
    ("8.8.8.8", False), ("2606:4700:4700::1111", False),
    ("64:ff9b::808:808", False), ("2002:808:808::", False), ("::ffff:8.8.8.8", False),
    ("::ffff:127.0.0.1", True), ("64:ff9b::a00:1", True), ("2002:a9fe:a9fe::1", True),
    ("100.64.0.1", True), ("fe80::1%eth0", True),
])
def test_refused_ip_embedded_v4(text: str, refused: bool) -> None:
    """嵌入 IPv4 的三种写法按嵌入的 IPv4 判：公网放行，私网拒（Review Focus 第 1 条）。"""
    assert refused_ip(ip_address(text)) is refused


@pytest.mark.parametrize("url", [
    "http://ｍｅｔａｄａｔａ.google.ｉｎｔｅｒｎａｌ/",     # 全角云元数据名
    "http://ｌｏｃａｌｈｏｓｔ/",                         # 全角 localhost
    "http://ＬＯＣＡＬＨＯＳＴ．/",                       # 全角大写加全角末尾点
    "http://ｎａｓ．ｌｏｃａｌ/",                         # 全角点分隔的局域网后缀
    "http://local­host/",                           # 软连字符在 IDNA 里被删掉
    "http://１２７．０．０．１/",                         # 全角数字写的回环地址
])
async def test_hostname_rules_apply_after_normalization(url: str) -> None:
    """主机名规则对规范化（NFKC、IDNA）之后的主机判：全角写法同样 ``private_address``，
    不解析、``connect_tcp`` 0 次、不过闸。"""
    rig = make_rig()
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, url, purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "private_address"
    assert rig.resolver.calls == [] and rig.network.connects == [] and rig.gate.decisions == {}
