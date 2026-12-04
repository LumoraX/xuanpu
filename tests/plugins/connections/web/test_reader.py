"""``GatedWebReader`` 的上限、重定向、闸门与请求头（设计稿第 6.1 节第 2、3 条，Review Focus 第 2、3 条）。"""

from __future__ import annotations

import threading
import time
import zlib
from typing import TYPE_CHECKING, Any

import anyio
import pytest

from plugins.connections.web import extract
from plugins.connections.web.reader import _Body
from server.kernel.connectors.web import WebReadRefused
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.plugins.connections.web.fake_site import (
    PUBLIC_IP,
    FakeResolver,
    FakeSite,
    Reply,
    page,
    redirect,
)
from tests.plugins.connections.web.rig import NOW, Rig, make_rig

if TYPE_CHECKING:
    from collections.abc import Iterator

A = scope_for("own_a")
URL = "https://example.com/a?q=secret"
MAX = 2_000_000
HTML = "text/html; charset=utf-8"


def _rig_with(reply: Reply | Any, url: str = "/a?q=secret", **kw: Any) -> Rig:
    """example.com 上挂一个回应。"""
    site = FakeSite()
    site.add("example.com", url, reply)
    return make_rig(site=site, **kw)


async def _refused(rig: Rig, url: str = URL, **kw: Any) -> WebReadRefused:
    """读一次，必须被拒。"""
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(A, url, purpose=kw.pop("purpose", UsagePurpose.OWNER_TASK), **kw)
    return e.value


def _endless(size: int = 65_536) -> Iterator[bytes]:
    """无穷无尽的正文。"""
    while True:
        yield b"a" * size


def _gzip(data: bytes) -> bytes:
    """gzip 压缩。"""
    packer = zlib.compressobj(9, zlib.DEFLATED, 16 + zlib.MAX_WBITS)
    return packer.compress(data) + packer.flush()


async def test_limits_content_length_refused_before_body() -> None:
    """``Content-Length: 3000000`` → ``too_large``，正文一个字节都没收。"""
    rig = _rig_with(lambda: Reply(headers=[("Content-Type", "text/plain")],
                                  content_length=3_000_000, body=_endless()))
    assert (await _refused(rig)).reason == "too_large"
    assert rig.network.body_bytes_sent == 0
    (record,) = rig.gate.decisions.values()
    assert record.outcome == "failed"


async def test_limits_chunked_counts_while_receiving() -> None:
    """分块正文 2 000 001 字节、没有 ``Content-Length`` → ``too_large``；恰好 2 000 000 读得到。"""
    big = _rig_with(lambda: Reply(headers=[("Content-Type", "text/plain")], chunked=True,
                                  body=[b"a" * 100_000] * 20 + [b"a"]))
    assert (await _refused(big)).reason == "too_large"
    ok = _rig_with(lambda: Reply(headers=[("Content-Type", "text/plain")], chunked=True,
                                 body=[b"a" * 100_000] * 20))
    obs = await ok.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    assert obs.summary == "a" * 8000


async def test_limits_gzip_bomb_stops_at_cap() -> None:
    """约 100 KB 的 gzip 解出 50 MB：在解压 2 MB 处 ``too_large``，不会把 50 MB 解出来。"""
    bomb = _gzip(b"\0" * 50_000_000)
    assert len(bomb) < 100_000
    rig = _rig_with(Reply(headers=[("Content-Type", "text/plain"),
                                   ("Content-Encoding", "gzip")], body=[bomb]))
    assert (await _refused(rig)).reason == "too_large"
    body = _Body(MAX, "gzip")
    with pytest.raises(WebReadRefused) as e:
        body.feed(bomb)
    assert e.value.reason == "too_large"
    assert body._size <= MAX + 1  # noqa: SLF001 —— 断言解压确实停在上限处


async def test_limits_gzip_and_deflate_pages_decoded() -> None:
    """正常的 gzip、deflate 页面照读；不认识的压缩方式 → ``not_text``。"""
    gz = _rig_with(Reply(headers=[("Content-Type", "text/plain"), ("Content-Encoding", "gzip")],
                         body=[_gzip("压缩的正文".encode())]))
    assert (await gz.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)).summary == "压缩的正文"
    df = _rig_with(Reply(headers=[("Content-Type", "text/plain"),
                                  ("Content-Encoding", "deflate")],
                         body=[zlib.compress("deflate 正文".encode())]))
    assert (await df.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)).summary == "deflate 正文"
    br = _rig_with(Reply(headers=[("Content-Type", "text/plain"), ("Content-Encoding", "br")],
                         body=[b"x"]))
    assert (await _refused(br)).reason == "not_text"


async def test_limits_slow_server_times_out() -> None:
    """每秒 1 字节的慢服务器，``timeout=0.2`` 下 0.2±0.1 秒内 ``timeout``。"""
    rig = _rig_with(lambda: Reply(headers=[("Content-Type", "text/plain")], chunked=True,
                                  body=_endless(1), chunk_delay=1.0), timeout_seconds=0.2)
    start = time.monotonic()
    assert (await _refused(rig)).reason == "timeout"
    assert 0.1 <= time.monotonic() - start <= 0.3


async def test_limits_redirect_hops() -> None:
    """5 跳读得到；6 跳 → ``http_error``，状态码是最后一跳的 302。"""
    site = FakeSite()
    for i in range(6):
        site.add("example.com", f"/r{i}", redirect(f"/r{i + 1}"))
    site.add("example.com", "/r6", page("终点"))
    rig = make_rig(site=site)
    obs = await rig.reader.read(A, "https://example.com/r1", purpose=UsagePurpose.OWNER_TASK)
    assert (obs.summary, obs.ref) == ("终点", "https://example.com/r6")
    refused = await _refused(rig, "https://example.com/r0")
    assert (refused.reason, refused.http_status) == ("http_error", 302)


async def test_limits_content_types() -> None:
    """``application/pdf`` → ``not_text``；非 2xx → ``http_error`` 带状态码。"""
    pdf = _rig_with(Reply(headers=[("Content-Type", "application/pdf")], body=[b"%PDF"]))
    assert (await _refused(pdf)).reason == "not_text"
    err = _rig_with(Reply(status=500, headers=[("Content-Type", "text/html")], body=[b"x"]))
    refused = await _refused(err)
    assert (refused.reason, refused.http_status) == ("http_error", 500)


async def test_limits_needs_script_and_not_text() -> None:
    """html 正文 50 字、脚本占 80% → ``needs_script``；正文不足 200 字且没脚本 → ``not_text``。"""
    script = "<script>" + "var x = 1;" * 2000 + "</script>"
    html = f"<html><body><p>{'字' * 50}</p>{script}</body></html>"
    assert len(script) / len(html.encode()) > 0.8
    rig = _rig_with(page(html, content_type=HTML))
    assert (await _refused(rig)).reason == "needs_script"
    short = _rig_with(page(f"<html><body><p>{'字' * 50}</p></body></html>", content_type=HTML))
    assert (await _refused(short)).reason == "not_text"
    empty = _rig_with(page("   ", content_type="text/plain"))
    assert (await _refused(empty)).reason == "not_text"


async def test_html_page_title_text_and_links() -> None:
    """html 页面：摘要是标题加正文；链接绝对化、只留 http(s)、去重。"""
    body = "".join(f"<p>第 {i} 段正文，讲宁拓储能去年的营收与毛利。</p>" for i in range(20))
    links = ('<a href="/x">x</a><a href="/x#f">x</a><a href="//other.test/y">y</a>'
             '<a href="mailto:a@b.c">m</a><a href="javascript:alert(1)">j</a>')
    html = (f"<html><head><title>宁拓年报</title></head><body><article>{body}{links}"
            "</article></body></html>")
    rig = _rig_with(page(html, content_type=HTML))
    obs, found = await rig.reader.read_page(A, URL, purpose=UsagePurpose.OWNER_TASK)
    assert obs.summary.startswith("宁拓年报\n第 0 段正文")
    assert found == ("https://example.com/x", "https://other.test/y")
    assert (obs.source, obs.kind, obs.ref, obs.fetched_at) == ("web", "page", URL, NOW)
    assert obs.label.trust == "external" and len(obs.external_id) == 16


async def test_relative_and_protocol_relative_redirects() -> None:
    """``Location`` 相对路径与协议相对（``//host/``）按当前网址绝对化后整套复核。"""
    site = FakeSite()
    site.add("example.com", "/dir/a", redirect("b?x=1"))
    site.add("example.com", "/dir/b?x=1", redirect("//other.test/c"))
    site.add("other.test", "/c", page("到了"))
    site.add("example.com", "/evil", redirect("//127.0.0.1/admin"))
    site.add("example.com", "/evil2", redirect("//intranet/"))
    rig = make_rig(site=site, resolver=FakeResolver({"other.test": ["8.8.8.8"]}))
    obs = await rig.reader.read(A, "https://example.com/dir/a", purpose=UsagePurpose.OWNER_TASK)
    assert (obs.summary, obs.ref) == ("到了", "https://other.test/c")
    assert ("8.8.8.8", 443) in rig.network.connects
    for path in ("/evil", "/evil2"):
        refused = await _refused(rig, f"https://example.com{path}")
        assert refused.reason == "private_address"


async def test_gate() -> None:
    """VERIFICATION 快到上限 → ``gate_denied`` 连接 0 次；外部标签 → R2；成功判定 ``done``、摘要只有主机。"""
    near = _rig_with(page("正文"), budget="near_cap")
    refused = await _refused(near, purpose=UsagePurpose.VERIFICATION)
    assert refused.reason == "gate_denied" and near.network.connects == []
    rig = _rig_with(page("正文"))
    refused = await _refused(rig, labels=[EXTERNAL_LABEL])
    assert refused.reason == "gate_denied" and rig.network.connects == []
    (denied,) = rig.gate.decisions.values()
    assert denied.rule == "R2"
    await rig.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    done = [r for r in rig.gate.decisions.values() if r.verdict == "allow"]
    assert len(done) == 1 and done[0].outcome == "done"
    summary = done[0].request.summary
    assert summary == "读一个网页（主机 example.com）"
    assert "?" not in summary and "/a" not in summary and "secret" not in summary


async def test_cancelled_read_records_failed() -> None:
    """读到一半被取消：判定记 ``failed``（屏蔽取消）。"""
    rig = _rig_with(lambda: Reply(headers=[("Content-Type", "text/plain")], chunked=True,
                                  body=_endless(1), chunk_delay=1.0))
    with anyio.move_on_after(0.05):
        await rig.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    (record,) = rig.gate.decisions.values()
    assert record.outcome == "failed"


async def test_headers_fixed() -> None:
    """请求头只有 Host、User-Agent、Accept、Accept-Encoding，不带任何主人信息、不带 Cookie。"""
    rig = _rig_with(page("正文"))
    await rig.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    (headers,) = rig.site.requests
    assert [k for k, _ in headers] == ["Host", "User-Agent", "Accept", "Accept-Encoding"]
    assert dict(headers)["Host"] == "example.com"
    assert dict(headers)["User-Agent"] == "XuanpuReader/1.0"
    assert dict(headers)["Accept-Encoding"] == "gzip, deflate"


async def test_tls_uses_hostname_while_connecting_vetted_ip() -> None:
    """连的是核过的 IP，TLS 的 SNI 仍是主机名。"""
    rig = _rig_with(page("正文"))
    await rig.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    assert rig.network.connects == [(PUBLIC_IP, 443)]
    assert rig.network.tls_names == ["example.com"]


async def test_unresolvable_host_is_http_error() -> None:
    """解析不出地址 → ``http_error``，没有状态码；判定记 ``failed``。"""
    rig = make_rig()
    refused = await _refused(rig, "https://nowhere.test/")
    assert (refused.reason, refused.http_status) == ("http_error", None)
    (record,) = rig.gate.decisions.values()
    assert record.outcome == "failed"


@pytest.mark.parametrize("charset", ["punycode", "idna"])
async def test_dangerous_charset_read_as_utf8(charset: str) -> None:
    """``charset=punycode``（解码平方复杂度）、``charset=idna``（抛 ``UnicodeError``）不在白名单：
    按 UTF-8 读，很快交回正文，不卡住、不漏未处理异常。"""
    body = "-" + "9" * 1_000_000
    rig = _rig_with(page(body, content_type=f"text/plain; charset={charset}"))
    start = time.monotonic()
    with anyio.fail_after(5):
        obs = await rig.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    assert time.monotonic() - start < 2
    assert obs.summary == body[:8000]
    (record,) = rig.gate.decisions.values()
    assert record.outcome == "done"


async def test_whitelisted_and_unknown_charsets() -> None:
    """白名单里的 gbk 照它解；不认识的字符集按 UTF-8 读（不再是 ``not_text``）。"""
    gbk = _rig_with(Reply(headers=[("Content-Type", "text/plain; charset=GBK")],
                          body=["国标码正文".encode("gbk")]))
    assert (await gbk.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)).summary == "国标码正文"
    odd = _rig_with(page("正文", content_type="text/plain; charset=no-such-thing"))
    assert (await odd.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)).summary == "正文"


async def test_slow_extraction_counts_toward_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """抽正文也算在总时限里：抽取卡住时 ``timeout=0.2`` 下 0.5 秒内 ``timeout``，判定记 ``failed``。"""
    release = threading.Event()

    def stuck(html: str, base_url: str) -> Any:
        """一直卡着，直到测试放行。"""
        release.wait(10)
        raise AssertionError("不该等到抽取跑完")

    monkeypatch.setattr(extract, "_extract_sync", stuck)
    rig = _rig_with(page("<html><body><p>正文</p></body></html>", content_type=HTML),
                    timeout_seconds=0.2)
    start = time.monotonic()
    try:
        assert (await _refused(rig)).reason == "timeout"
        assert time.monotonic() - start <= 0.5
    finally:
        release.set()
    (record,) = rig.gate.decisions.values()
    assert record.outcome == "failed"


async def test_done_record_has_final_host_only() -> None:
    """重定向到别的主机：``done`` 的回执只记最终主机，不含协议、端口、路径与查询串。"""
    site = FakeSite()
    site.add("example.com", "/a?q=secret", redirect("https://other.test/b?token=secret"))
    site.add("other.test", "/b?token=secret", page("到了"))
    rig = make_rig(site=site, resolver=FakeResolver({"other.test": ["8.8.8.8"]}))
    await rig.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    (record,) = rig.gate.decisions.values()
    assert (record.outcome, record.receipt_ref) == ("done", "host:other.test")
    assert record.request.summary == "读一个网页（主机 example.com）"


class _CancellingGate(TableGate):
    """记结果时先把外层取消掉再真记：不屏蔽取消的话这次记录会丢。"""

    scope_to_cancel: anyio.CancelScope | None = None

    async def record(self, scope: Any, decision_id: str, *, outcome: Any,
                     receipt_ref: str | None) -> None:
        """取消外层，让出一次，再记。"""
        assert self.scope_to_cancel is not None
        self.scope_to_cancel.cancel()
        await anyio.sleep(0.01)
        await super().record(scope, decision_id, outcome=outcome, receipt_ref=receipt_ref)


async def test_done_record_shielded_from_cancel() -> None:
    """成功路径记 ``done`` 时外层被取消：仍然记上（屏蔽取消）。"""
    gate = _CancellingGate(FakeBudget("normal"))
    rig = _rig_with(page("正文"), gate=gate)
    with anyio.CancelScope() as outer:
        gate.scope_to_cancel = outer
        await rig.reader.read(A, URL, purpose=UsagePurpose.OWNER_TASK)
    (record,) = rig.gate.decisions.values()
    assert record.outcome == "done"
