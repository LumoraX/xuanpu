"""读网页的契约套件（契约稿第 8.1 节）：假实现在 W3-0 跑，N7 的真实现继承同一个类再跑一遍。

用法：继承 ``WebReaderContract``，实现钩子 ``make_reader(pages, *, gate, switch)``：把 ``PageFixture``
翻译成自己的「对方网站」（假实现翻译成 ``Observation`` 或 ``WebReadRefused``；N7 的真实现翻译成
``httpx.MockTransport``），交回一个 ``WebReader``。不在 ``pages`` 里的网址按对方回 404 算。闸门一律是 ``TableGate(FakeBudget(state))``。

Review Focus 第 5 条：直接给的云元数据地址与「公网地址 302 到云元数据地址」都必须是 ``private_address``。

本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from server.kernel.connectors.web import MAX_BYTES, SUMMARY_CHARS, WebReadRefused
from server.kernel.errors import PlatformError
from server.kernel.gate.ports import EffectClass
from server.kernel.models.ports import UsagePurpose
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.fakes.web import FakeSearchSwitch

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.connectors.web import SearchSwitch, WebReader
    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import BudgetState

A = scope_for("own_a")
PAGE = "https://example.com/a"
METADATA = "http://169.254.169.254/latest/meta-data"


@dataclass(frozen=True)
class PageFixture:
    """测试里的一个网页（契约稿第 11.2 节）。

    Attributes:
        text: 抽出来的正文。
        size_bytes: 页面字节数；超过 ``MAX_BYTES`` 是 ``too_large``。
        delay_seconds: 对方多久才回；超过 ``TIMEOUT_SECONDS`` 是 ``timeout``。
        redirect_to: 给了就是一次 302 跳到这里（之后按跳到的地址再判）。
    """

    text: str
    size_bytes: int = 1000
    delay_seconds: float = 0.0
    redirect_to: str | None = None


class WebReaderContract:
    """``WebReader`` 的契约：搜索开关、协议、内网与元数据地址、大小与超时、标签、过闸。"""

    def make_reader(self, pages: Mapping[str, PageFixture], *, gate: Gate,
                    switch: SearchSwitch) -> WebReader:
        """钩子：用这些网页、这个闸门与这个搜索开关造一个读网页器。"""
        raise NotImplementedError

    def _rig(self, pages: Mapping[str, PageFixture] | None = None, *,
             budget: BudgetState = "normal",
             switch: SearchSwitch | None = None) -> tuple[WebReader, TableGate]:
        """造读网页器与它用的闸门；缺省一页 ``PAGE``、搜索开着。"""
        gate = TableGate(FakeBudget(budget))
        reader = self.make_reader(pages if pages is not None else {PAGE: PageFixture("正文")},
                                  gate=gate, switch=switch or FakeSearchSwitch(on=True))
        return reader, gate

    async def _refused(self, reader: WebReader, url: str,
                       purpose: UsagePurpose = UsagePurpose.OWNER_TASK) -> WebReadRefused:
        """读一次，必须被拒，交回那个异常。"""
        with pytest.raises(WebReadRefused) as e:
            await reader.read(A, url, purpose=purpose)
        return e.value

    async def test_web_read_off_when_owner_search_disconnected(self) -> None:
        """搜索开关关着：先于一切抛 ``off``，闸门一条请求也没收到；开回来同一网址读得到。"""
        switch = FakeSearchSwitch(on=False)
        reader, gate = self._rig(switch=switch)
        assert (await self._refused(reader, PAGE)).reason == "off"
        assert (await self._refused(reader, METADATA)).reason == "off"
        assert gate.decisions == {}
        switch.on = True
        obs = await reader.read(A, PAGE, purpose=UsagePurpose.OWNER_TASK)
        assert obs.summary == "正文"

    @pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.com/a",
                                     "javascript:alert(1)", "gopher://example.com/"])
    async def test_rejects_non_http_scheme(self, url: str) -> None:
        """只认 http、https。"""
        reader, _ = self._rig()
        assert (await self._refused(reader, url)).reason == "scheme"

    @pytest.mark.parametrize("url", [
        "http://127.0.0.1/", "http://10.0.0.5/", "http://192.168.1.1/", "http://172.16.0.1/",
        METADATA, "http://localhost:8080/", "http://[::1]/",
        "http://[::ffff:169.254.169.254]/", "http://metadata.google.internal/"])
    async def test_rejects_private_and_metadata_addresses(self, url: str) -> None:
        """内网、回环、链路本地、云元数据地址一律 ``private_address``。"""
        reader, _ = self._rig()
        assert (await self._refused(reader, url)).reason == "private_address"

    async def test_redirect_to_metadata_is_private(self) -> None:
        """公网地址 302 到云元数据地址（Review Focus 第 5 条），或跳到内网，同样 ``private_address``。"""
        pages = {"https://example.com/r": PageFixture("x", redirect_to="http://169.254.169.254/"),
                 "https://example.com/r2": PageFixture("x", redirect_to="http://10.1.2.3/admin"),
                 "https://example.com/ok": PageFixture("x", redirect_to=PAGE),
                 PAGE: PageFixture("跳过来的正文")}
        reader, _ = self._rig(pages)
        assert (await self._refused(reader, "https://example.com/r")).reason == "private_address"
        assert (await self._refused(reader, "https://example.com/r2")).reason == "private_address"
        obs = await reader.read(A, "https://example.com/ok", purpose=UsagePurpose.OWNER_TASK)
        assert obs.summary == "跳过来的正文"

    async def test_size_and_timeout_limits(self) -> None:
        """恰好 2 MB 读得到；多 1 字节 ``too_large``；10.5 秒 ``timeout``。"""
        pages = {"https://example.com/max": PageFixture("满", size_bytes=MAX_BYTES),
                 "https://example.com/big": PageFixture("大", size_bytes=MAX_BYTES + 1),
                 "https://example.com/slow": PageFixture("慢", delay_seconds=10.5)}
        reader, _ = self._rig(pages)
        ok = await reader.read(A, "https://example.com/max", purpose=UsagePurpose.OWNER_TASK)
        assert ok.summary == "满"
        assert (await self._refused(reader, "https://example.com/big")).reason == "too_large"
        assert (await self._refused(reader, "https://example.com/slow")).reason == "timeout"

    async def test_result_trust_external(self) -> None:
        """结果一律外部内容，``ref`` 是原网址，正文截到 ``SUMMARY_CHARS`` 字；过闸并记下结果。"""
        reader, gate = self._rig({PAGE: PageFixture("字" * 9000)})
        obs = await reader.read(A, PAGE, purpose=UsagePurpose.OWNER_TASK)
        assert (obs.source, obs.kind, obs.ref, obs.label.trust) == ("web", "page", PAGE,
                                                                     "external")
        assert len(obs.summary) == SUMMARY_CHARS
        (record,) = gate.decisions.values()
        assert (record.request.effect, record.request.action, record.request.change) == (
            EffectClass.SEARCH, "web.read", "none")
        assert record.request.purpose == UsagePurpose.OWNER_TASK
        assert record.outcome == "done"

    async def test_gate_denied_when_verification_near_cap(self) -> None:
        """快到上限：查证用途被闸门拒（``gate_denied``），主人当下交代的照读。"""
        reader, _ = self._rig(budget="near_cap")
        refused = await self._refused(reader, PAGE, UsagePurpose.VERIFICATION)
        assert refused.reason == "gate_denied"
        obs = await reader.read(A, PAGE, purpose=UsagePurpose.OWNER_TASK)
        assert obs.summary == "正文"

    async def test_refused_is_platform_error(self) -> None:
        """拒绝是平台异常：错误码 ``web_read_refused``，错误信封的状态是整数 502；
        对方网页的状态码在 ``http_status``。"""
        reader, _ = self._rig()
        refused = await self._refused(reader, "https://example.com/missing")
        assert isinstance(refused, PlatformError)
        assert (refused.code, refused.status) == ("web_read_refused", 502)
        assert (refused.reason, refused.http_status) == ("http_error", 404)
