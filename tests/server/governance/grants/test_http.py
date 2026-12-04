"""``/v2/grants*`` 六条接口（契约稿第 13.1 节）：形状、主人隔离、冲突 409、段关着 404。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from server.composition import Composer, gate, grants, import_event_modules
from server.contexts.steward.extensions import ScheduledTurns
from server.kernel.commands import CommandBus
from server.kernel.gate.ports import Origin
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes import composition_filler
from tests.fakes.scope import scope_for
from tests.server.governance.grants.rig import fake_oc_specs
from tests.server.test_v2_wiring import config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}
BUTLER = scope_for("own_a", Actor("butler", "butler"))
VIEW_KEYS = {"id", "state", "summary", "effect", "actions", "counterparty", "conditions", "until",
             "schedule", "created_at", "confirmed_at", "revoked_at", "uses_count"}


class _NoTurns:
    """本例用不到到点的一轮。"""

    async def run(self, scope: Any, *, commission_id: str, brief: str, source: str,
                  labels: Any) -> None:
        """不该被调。"""
        raise AssertionError("HTTP 用例不该触发到点的一轮")


def _composer(*, on: bool = True) -> Composer:
    """真闸门、真授权模块与补齐的假端口；``on`` 为假时授权段关着。"""
    cfg = config(v2=True, grants=on)
    composer = Composer(cfg.v1, server=cfg, v2=cfg.v2)
    import_event_modules()
    gate.compose(composer)
    grants.compose(composer)
    for spec in fake_oc_specs():
        composer.register_command(spec)
    composer.provide(ScheduledTurns, _NoTurns())  # 管家的组合模块不在本例里
    composition_filler.compose(composer)
    composer.finish()
    return composer


async def _client(world: Any, composer: Composer) -> httpx.AsyncClient:
    """挂在应用上的客户端。"""
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    return httpx.AsyncClient(transport=transport, base_url="http://xuanpu")


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """段开着的应用。"""
    composer = _composer()
    async with await _client(world, composer) as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


async def _propose(composer: Composer) -> str:
    """管家复述一条（老周、回邀请），交回授权号。"""
    result = await composer.port(CommandBus).dispatch(
        BUTLER, "grants.propose", {"actions": ["outbound.respond_invite"], "people": "老周"},
        labels=(OWNER_LABEL,), origin=Origin.BUTLER_DRAFTED)
    assert result.ok, result.reason
    return str(result.data["id"])


async def test_shapes_and_flow(client: httpx.AsyncClient) -> None:
    """列表、详情、确认、延期、用到、收回的形状与状态。"""
    gid = await _propose(client.composer)  # type: ignore[attr-defined]
    listed = (await client.get("/v2/grants?state=proposed", headers=A)).json()
    assert [g["id"] for g in listed["grants"]] == [gid]
    view = (await client.get(f"/v2/grants/{gid}", headers=A)).json()
    assert set(view) == VIEW_KEYS and view["state"] == "proposed"
    assert view["actions"][0]["name"] == "outbound.respond_invite"
    confirmed = await client.post(f"/v2/grants/{gid}/confirm", headers=A)
    assert confirmed.status_code == 200 and confirmed.json()["data"]["state"] == "active"
    again = await client.post(f"/v2/grants/{gid}/confirm", headers=A)
    assert again.status_code == 409 and again.json()["error"]["code"] == "grant_state_conflict"
    extended = await client.post(f"/v2/grants/{gid}/extend", headers=A,
                                 json={"until": "2027-06-01"})
    assert extended.status_code == 200 and extended.json()["data"]["until"].startswith("2027-06")
    bad = await client.post(f"/v2/grants/{gid}/extend", headers=A, json={"until": "2099-01-01"})
    assert bad.status_code == 400
    assert (await client.get(f"/v2/grants/{gid}/uses", headers=A)).json() == {"uses": []}
    revoked = await client.delete(f"/v2/grants/{gid}", headers=A)
    assert revoked.status_code == 200 and revoked.json()["data"]["state"] == "revoked"
    active = (await client.get("/v2/grants?state=active", headers=A)).json()
    assert active == {"grants": []}


async def test_other_owner_404(client: httpx.AsyncClient) -> None:
    """主人 B 拿 A 的授权号一律 404。"""
    gid = await _propose(client.composer)  # type: ignore[attr-defined]
    assert (await client.get(f"/v2/grants/{gid}", headers=B)).status_code == 404
    assert (await client.post(f"/v2/grants/{gid}/confirm", headers=B)).status_code == 404
    assert (await client.delete(f"/v2/grants/{gid}", headers=B)).status_code == 404
    assert (await client.get(f"/v2/grants/{gid}/uses", headers=B)).status_code == 404
    missing = await client.get("/v2/grants/grt_nope", headers=A)
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "grant_not_found"
    assert (await client.get("/v2/grants", headers=B)).json() == {"grants": []}


async def test_segment_off_404(world: Any) -> None:
    """授权段关着：``/v2/grants`` 404。"""
    async with await _client(world, _composer(on=False)) as http:
        assert (await http.get("/v2/grants", headers=A)).status_code == 404
