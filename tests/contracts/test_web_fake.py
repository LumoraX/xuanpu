"""用假实现跑读网页的契约套件（契约稿第 8.1 节），外加假实现与字面地址判定自己的用例。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.kernel.connectors.sources import Observation
from server.kernel.connectors.web import (
    MAX_BYTES,
    SUMMARY_CHARS,
    TIMEOUT_SECONDS,
    WebReadRefused,
    is_private_host,
)
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.contracts.web_suite import PAGE, A, PageFixture, WebReaderContract
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.web import FakeSearchSwitch, FakeWebReader, check_url

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.connectors.web import SearchSwitch, WebReader
    from server.kernel.gate.ports import Gate

FETCHED_AT = datetime(2026, 12, 1, 9, tzinfo=UTC)
MAX_HOPS = 5


def _observation(url: str, text: str) -> Observation:
    """预设的网页观测：外部内容，正文截到 ``SUMMARY_CHARS`` 字。"""
    return Observation("web", url, "page", text[:SUMMARY_CHARS], url, FETCHED_AT, EXTERNAL_LABEL)


def _translate(url: str, pages: Mapping[str, PageFixture]) -> Observation | WebReadRefused:
    """把 ``PageFixture`` 翻成假实现的预设：跟着重定向走，每一跳都按协议与字面地址再判。"""
    current = url
    for _ in range(MAX_HOPS):
        page = pages.get(current)
        if page is None:
            return WebReadRefused("http_error", http_status=404)
        if page.redirect_to is None:
            if page.size_bytes > MAX_BYTES:
                return WebReadRefused("too_large")
            if page.delay_seconds > TIMEOUT_SECONDS:
                return WebReadRefused("timeout")
            return _observation(url, page.text)
        try:
            check_url(page.redirect_to)
        except WebReadRefused as refused:
            return refused
        current = page.redirect_to
    return WebReadRefused("http_error", http_status=310)


class TestFakeWebReader(WebReaderContract):
    """``FakeWebReader`` 过读网页契约。"""

    def make_reader(self, pages: Mapping[str, PageFixture], *, gate: Gate,
                    switch: SearchSwitch) -> WebReader:
        """把每个网址翻成预设的观测或拒绝。"""
        return FakeWebReader({url: _translate(url, pages) for url in pages},
                             gate=gate, switch=switch)


async def test_off_reads_nothing() -> None:
    """开关关着：页面一次也没被取。"""
    reader = FakeWebReader({PAGE: _observation(PAGE, "x")}, switch=FakeSearchSwitch(on=False))
    with pytest.raises(WebReadRefused):
        await reader.read(A, PAGE, purpose=UsagePurpose.OWNER_TASK)
    assert reader.reads == []


async def test_private_checked_before_gate() -> None:
    """内网地址在过闸之前就拒：闸门没收到请求，页面没被取。"""
    gate = TableGate(FakeBudget())
    reader = FakeWebReader({}, gate=gate)
    with pytest.raises(WebReadRefused) as e:
        await reader.read(A, "http://169.254.169.254/latest/meta-data",
                          purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "private_address"
    assert gate.decisions == {} and reader.reads == []


async def test_labels_passed_through_and_missing_page_recorded_failed() -> None:
    """标签原样进闸门；查不到的页面判定记 ``failed``。"""
    gate = TableGate(FakeBudget())
    reader = FakeWebReader({}, gate=gate)
    with pytest.raises(WebReadRefused):
        await reader.read(A, PAGE, purpose=UsagePurpose.OWNER_TASK, labels=[OWNER_LABEL])
    (record,) = gate.decisions.values()
    assert record.request.input_labels == (OWNER_LABEL,)
    assert record.outcome == "failed"
    assert reader.reads == [PAGE]


@pytest.mark.parametrize(("host", "private"), [
    ("169.254.169.254", True), ("2852039166", True), ("[::1]", True), ("::ffff:10.0.0.1", True),
    ("0.0.0.0", True), ("100.64.0.1", True), ("fd00::1", True), ("LOCALHOST", True),
    ("a.localhost", True), ("metadata.google.internal.", True), ("", True),
    ("example.com", False), ("93.184.216.34", False), ("2606:4700::1", False)])
def test_is_private_host(host: str, private: bool) -> None:
    """字面地址判定：内网、回环、链路本地、元数据（含整数写法与 IPv4 映射）都算。"""
    assert is_private_host(host) is private
