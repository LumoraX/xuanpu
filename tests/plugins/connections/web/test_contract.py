"""真 ``GatedWebReader`` 跑 ``WebReaderContract``（设计稿第 6.1 节第 1 条），另接真搜索开关跑一例。

钩子把 ``PageFixture`` 翻成假网络后端上的 HTTP/1.1 回应：正文用 ``text/plain``（``text/plain`` 没有 200
字门槛），不足 ``size_bytes`` 时用空格补足（抽正文时去掉首尾空白）；``redirect_to`` 翻成 302；
``delay_seconds`` 按 ``timeout/10`` 缩放（读网页器的限时设成 0.5 秒，10.5 秒的慢页面等 0.525 秒）。
example.com 由假解析器解析成公网地址。
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.contexts.connections.application.search import ConnectionSearchSwitch
from server.contexts.connections.domain.models import SearchSettings
from server.kernel.connectors.web import MAX_BYTES, SUMMARY_CHARS, WebReadRefused
from server.kernel.models.ports import UsagePurpose
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.web_suite import PAGE, PageFixture, WebReaderContract
from tests.fakes.gate import TableGate
from tests.fakes.models import FakeBudget
from tests.fakes.scope import scope_for
from tests.plugins.connections.web.fake_site import FakeSite, Reply, redirect
from tests.plugins.connections.web.rig import make_rig

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.connectors.web import SearchSwitch, WebReader
    from server.kernel.gate.ports import Gate

TIMEOUT = 0.5
SCALE = TIMEOUT / 10


def _reply(fixture: PageFixture) -> Reply:
    """一个 ``PageFixture`` 翻成的回应。"""
    if fixture.redirect_to is not None:
        return redirect(fixture.redirect_to)
    body = fixture.text.encode()
    body += b" " * max(0, fixture.size_bytes - len(body))
    return Reply(headers=[("Content-Type", "text/plain; charset=utf-8")], body=[body],
                 delay=fixture.delay_seconds * SCALE)


def _site(pages: Mapping[str, PageFixture]) -> FakeSite:
    """把网页表翻成假网站。"""
    site = FakeSite()
    for url, fixture in pages.items():
        parts = urlsplit(url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        site.add(parts.netloc, target, _reply(fixture))
    return site


class TestGatedWebReader(WebReaderContract):
    """真实现接假网络跑契约。"""

    def make_reader(self, pages: Mapping[str, PageFixture], *, gate: Gate,
                    switch: SearchSwitch) -> WebReader:
        """用这些网页、这个闸门与这个搜索开关造真读网页器。"""
        assert isinstance(gate, TableGate)
        return make_rig(site=_site(pages), gate=gate, switch=switch, max_bytes=MAX_BYTES,
                        timeout_seconds=TIMEOUT, text_chars=SUMMARY_CHARS).reader


async def test_follows_connection_search_switch() -> None:
    """接 W3-0 的真 ``ConnectionSearchSwitch``：主人把搜索关了 → ``off``，打开后读到。"""
    storage = MemoryStorage()
    owner = scope_for("own_a")
    docs = ConnectionDocuments()
    gate = TableGate(FakeBudget("normal"))
    rig = make_rig(site=_site({PAGE: PageFixture("正文")}), gate=gate,
                   switch=ConnectionSearchSwitch(lambda: storage))

    async def put(enabled: bool) -> None:
        """改写主人的搜索设置。"""
        _, version = await docs.search(storage.documents, owner)
        async with storage.unit_of_work(owner) as uow:
            await docs.put_search(uow.documents, owner, SearchSettings(enabled=enabled),
                                  expected_version=version)

    await put(False)
    with pytest.raises(WebReadRefused) as e:
        await rig.reader.read(owner, PAGE, purpose=UsagePurpose.OWNER_TASK)
    assert e.value.reason == "off"
    assert gate.decisions == {} and rig.network.connects == []
    await put(True)
    obs = await rig.reader.read(owner, PAGE, purpose=UsagePurpose.OWNER_TASK)
    assert obs.summary == "正文"
