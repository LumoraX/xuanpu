"""N7 的接线与 ``GET /v2/workshop/consults/{id}``（第 6.1 节第 9、10 条）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest

from plugins.connections.web.reader import GatedWebReader
from server.api import create_app
from server.composition import Composer, compose_all
from server.composition.workshop import ARTISANS_DIR
from server.contexts.workshop.adapters.roster import PackageRoster
from server.contexts.workshop.api import ConsultSpec, JobSpec, WorkshopApi
from server.contexts.workshop.application.ports import ConsultViews, JobExecutor, WebPageReader
from server.kernel.connectors.sources import WebSearch
from server.kernel.connectors.web import SearchSwitch, WebReader
from server.kernel.errors import InvalidRequestError
from server.kernel.export import DocumentExportable
from server.kernel.storage.ports import Storage
from tests.fakes.web import FakeSearchSwitch
from tests.server.test_v2_wiring import config, handler_names
from tests.server.workshop.research.support import ConsultExecutor, ScriptedSearch
from tests.server.workshop.support import A

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

MODULES = ["server.composition.workshop", "server.composition.research",
           "tests.fakes.composition_filler"]
HA = {"X-Test-Owner": "own_a"}
HB = {"X-Test-Owner": "own_b"}


def _composer(*, v2: bool = True, research: bool = True) -> Composer:
    """工坊与读网页的真接线，执行器、搜索与搜索开关用替身。"""
    return compose_all(config(v2=v2, research=research), modules=MODULES, overrides={
        JobExecutor: ConsultExecutor({}), WebSearch: ScriptedSearch(),
        SearchSwitch: FakeSearchSwitch()})


async def test_on_wires_reader_roster_and_handlers() -> None:
    """段生效：读网页真实现（同一实例作工坊的 WebPageReader）、名册四位、协调者订阅四种派工事件。"""
    composer = _composer()
    reader = composer.port(WebReader)
    assert isinstance(reader, GatedWebReader) and composer.port(WebPageReader) is reader
    assert composer.port(ConsultViews) is composer.port(WorkshopApi)
    ids = [a.id for a in await composer.port(WorkshopApi).artisans(A)]
    assert ids == ["document", "report", "researcher", "sheet"]
    assert {f"workshop.consult.{k}" for k in ("JobAccepted", "JobFailed", "JobCancelled",
                                               "JobBlocked")} <= handler_names(composer)


@pytest.mark.parametrize(("v2", "research"), [(False, True), (True, False)])
async def test_off_is_first_version(v2: bool, research: bool) -> None:
    """总开关或段关着：三位匠人（无 tools）、不交读网页与会诊视图、不订阅；会诊与带工具的派工被拒。"""
    composer = _composer(v2=v2, research=research)
    workshop = composer.port(WorkshopApi)
    cards = await workshop.artisans(A)
    assert cards == PackageRoster(ARTISANS_DIR).artisans()  # 与第一版名册逐字相同
    assert [a.id for a in cards] == ["document", "report", "sheet"]
    assert all(a.tools == () for a in cards)
    assert ConsultViews not in composer.ports() and WebPageReader not in composer.ports()
    assert not any(n.startswith("workshop.consult") for n in handler_names(composer))
    with pytest.raises(InvalidRequestError):
        await workshop.consult(A, ConsultSpec("q", ("document", "report")))
    with pytest.raises(InvalidRequestError):
        await workshop.dispatch(A, JobSpec("report", "查", tools=("web_read",)))


async def _client(world: Any, composer: Composer) -> httpx.AsyncClient:
    """接在组合根上的应用。"""
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    return httpx.AsyncClient(transport=transport, base_url="http://xuanpu")


@pytest.fixture
async def on(world: Any) -> AsyncIterator[tuple[httpx.AsyncClient, Composer]]:
    """段生效的应用。"""
    composer = _composer()
    async with await _client(world, composer) as http:
        yield http, composer


async def test_consult_route_shape_and_isolation(on: tuple[httpx.AsyncClient, Composer]) -> None:
    """契约稿第 13.1 节的形状；B 看不到 A 的（404 consult_not_found）；没有的同样 404。"""
    http, composer = on
    cid = await composer.port(WorkshopApi).consult(
        A, ConsultSpec("合同对我们有利吗", ("document", "researcher"), commission_id="c1"))
    got = await http.get(f"/v2/workshop/consults/{cid}", headers=HA)
    assert got.status_code == 200, got.text
    body = got.json()
    assert set(body) == {"consult_id", "question", "state", "artisan_ids", "conclusion",
                         "agreements", "disagreements", "artifact_ids"}
    assert (body["state"], body["artisan_ids"], body["conclusion"]) == (
        "running", ["document", "researcher"], None)
    for headers, path in ((HB, cid), (HA, "cns_nope")):
        missing = await http.get(f"/v2/workshop/consults/{path}", headers=headers)
        assert missing.status_code == 404 and missing.json()["error"]["code"] == "consult_not_found"


async def test_consult_route_404_when_off(world: Any) -> None:
    """段不生效：路由不存在，404。"""
    async with await _client(world, _composer(research=False)) as http:
        assert (await http.get("/v2/workshop/consults/x", headers=HA)).status_code == 404


async def test_export_and_erase_consults() -> None:
    """会诊文档是通用文档：核心导出带走（workshop.consult），注销后 0 条。"""
    composer = _composer()
    await composer.port(WorkshopApi).consult(A, ConsultSpec("q", ("document", "researcher")))
    storage = composer.port(Storage)
    rows: dict[str, list[dict[str, Any]]] = {}

    class Sink:
        """收导出的行。"""

        def write_jsonl(self, name: str, items: Any) -> None:
            """记下。"""
            rows[name] = list(items)

        def write_file(self, path: str, data: bytes) -> None:
            """不关心文件。"""

    exporter = DocumentExportable(storage, events=storage, inventory=storage)
    await exporter.export(A, Sink())  # type: ignore[arg-type]
    dumped = [r for rs in rows.values() for r in rs if r.get("collection") == "workshop.consult"]
    assert len(dumped) == 1
    await exporter.erase(A)
    assert await storage.documents.query(A, "workshop.consult", limit=10) is not None
    assert (await storage.documents.query(A, "workshop.consult", limit=10)).items == []


def test_on_without_search_composes_and_warns(caplog: pytest.LogCaptureFixture) -> None:
    """段生效但只接工坊（没有搜索、读网页）：照样组合成功，记 WARNING，联网代理不接。"""
    composer = compose_all(config(v2=True), modules=["server.composition.workshop",
                                                     "tests.fakes.composition_filler"],
                           overrides={JobExecutor: ConsultExecutor({})})
    assert WebPageReader not in composer.ports()
    assert any("匠人联网代理不接" in r.message for r in caplog.records)
