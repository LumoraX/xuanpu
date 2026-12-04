"""组合模块 ``inquiry`` 的接线与 HTTP（设计稿第 4 节、第 6.1 节第 11、13 条）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from server.api import create_app
from server.composition import Composer, compose_all, import_event_modules, inquiry
from server.contexts.steward.extensions import StewardExtension
from server.contexts.steward.inquiry.extension import InquiryExtension
from tests.server.steward.inquiry.composed import BUTLER, composed
from tests.server.test_v2_wiring import FILLER, config, handler_names

COMMANDS = {"inquiry.open", "inquiry.cancel"}
A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}

if TYPE_CHECKING:
    from tests.server.steward.inquiry.composed import World


def _bare(**kw: bool) -> Composer:
    """只调本线组合模块。"""
    cfg = config(**kw)  # type: ignore[arg-type]
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2)
    import_event_modules()
    inquiry.compose(composer)
    return composer


def test_off_registers_nothing() -> None:
    """第二版关、或段关：命令、查询、处理器、扩展一样都不登记。"""
    for composer in (_bare(v2=False), _bare(v2=True, inquiry=False)):
        assert composer.ports() == {}
        assert not set(composer.commands()) & COMMANDS
        assert "inquiry.list" not in composer.queries()
        assert "steward.inquiry" not in handler_names(composer)
        assert composer.extensions(StewardExtension) == ()


def test_on_registers_everything() -> None:
    """段开着：命令、查询、处理器、扩展都在；不交出端口。"""
    composer = _bare(v2=True)
    assert COMMANDS <= set(composer.commands()) and "inquiry.list" in composer.queries()
    assert "steward.inquiry" in handler_names(composer)
    assert [type(x) for x in composer.extensions(StewardExtension)] == [InquiryExtension]
    assert composer.ports() == {}


def test_off_full_composition_has_no_watch_timers_or_tools() -> None:
    """全组合、段关着：没有本线命令，管家扩展里没有 inquiry。"""
    composer = compose_all(config(v2=True, inquiry=False), modules=[FILLER])
    assert not set(composer.commands()) & COMMANDS
    assert all(e.name != "inquiry" for e in composer.extensions(StewardExtension))


async def _client(world: Any, w: World) -> httpx.AsyncClient:
    """挂在应用上的客户端。"""
    app = create_app(world.platform, composer=w.composer)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://xuanpu")


async def test_http_shapes_and_isolation(world: Any) -> None:
    """两条 GET：列表与单件；别的主人的 404 inquiry_not_found。"""
    w = await composed()
    opened = await w.open({"question": "老周好像换工作了", "subject": "老周", "urgency": "lead",
                           "trigger": "gap"}, scope=BUTLER)
    iid = opened.data["id"]
    async with await _client(world, w) as http:
        listed = await http.get("/v2/inquiries", headers=A, params={"state": "shelved"})
        assert listed.status_code == 200, listed.text
        assert [i["id"] for i in listed.json()["inquiries"]] == [iid]
        one = await http.get(f"/v2/inquiries/{iid}", headers=A)
        assert one.status_code == 200 and one.json()["state"] == "shelved"
        other = await http.get(f"/v2/inquiries/{iid}", headers=B)
        assert other.status_code == 404
        assert other.json()["error"]["code"] == "inquiry_not_found"
        assert (await http.get("/v2/inquiries", headers=B)).json() == {"inquiries": []}


async def test_http_off_404(world: Any) -> None:
    """段关着：两条都 404。"""
    w = await composed(inquiry_on=False)
    async with await _client(world, w) as http:
        assert (await http.get("/v2/inquiries", headers=A)).status_code == 404
        assert (await http.get("/v2/inquiries/inq_x", headers=A)).status_code == 404
