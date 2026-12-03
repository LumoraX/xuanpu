"""``/v2/memory`` 的看、改、忘三个接口：按主语与两个字的名字找、改正后只见新值、证实与撤回、
忘掉后不见、主人隔离、请求体不合法 400、开关关着 404。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from server.composition import Composer, compose_all
from tests.server.test_v1_wiring import config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

MODULES = ["server.composition.memory", "tests.fakes.composition_filler"]
A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关开着、接了真记忆的应用。"""
    composer = compose_all(config(), modules=MODULES)
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        yield http


async def _command(http: httpx.AsyncClient, name: str, payload: dict[str, Any],
                   headers: dict[str, str] = A) -> dict[str, Any]:
    """经「更多」的命令接口办一件事，断言办成并交回 ``data``。"""
    response = await http.post(f"/v2/commands/{name}", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    assert body["ok"] is True, body
    data: dict[str, Any] = body["data"]
    return data


async def _seed(http: httpx.AsyncClient) -> tuple[str, str, str]:
    """A 记下张三（别名老张）与他的两条事；返回（实体 id，职位那条 id，城市那条 id）。"""
    person = await _command(http, "memory.create_entity",
                            {"kind": "person", "name": "张三", "aliases": "老张"})
    title = await _command(http, "memory.record",
                           {"subject": person["id"], "predicate": "title", "value": "经理"})
    city = await _command(http, "memory.record",
                          {"subject": person["id"], "predicate": "city", "value": "杭州"})
    return person["id"], title["id"], city["id"]


async def _find(http: httpx.AsyncClient, query: str = "",
                headers: dict[str, str] = A) -> list[dict[str, Any]]:
    """``GET /v2/memory``，交回断言列表。"""
    response = await http.get(f"/v2/memory{query}", headers=headers)
    assert response.status_code == 200, response.text
    rows: list[dict[str, Any]] = response.json()["assertions"]
    return rows


async def test_get_by_subject_and_two_char_name(client: httpx.AsyncClient) -> None:
    """验收 3：``?subject=`` 列出这个人全部在用断言；``?q=老张`` 按两个字的名字找到。"""
    pid, title_id, city_id = await _seed(client)
    rows = await _find(client, f"?subject={pid}")
    assert {r["id"] for r in rows} == {title_id, city_id}
    assert all(r["subject"] == pid and r["state"] == "active" for r in rows)
    assert {"id", "predicate", "predicate_text", "value", "provenance", "source_ref",
            "revision_id", "label"} <= set(rows[0])
    assert {r["id"] for r in await _find(client, "?q=老张")} == {title_id, city_id}
    assert [r["id"] for r in await _find(client, "?q=杭州")] == [city_id]
    assert len(await _find(client, f"?subject={pid}&limit=1")) == 1


async def test_patch_value_then_only_new_value(client: httpx.AsyncClient) -> None:
    """验收 4（HTTP）：改正后只见新值；``include_inactive=true`` 还见被改掉的旧修订。"""
    pid, title_id, _ = await _seed(client)
    response = await client.patch(f"/v2/memory/{title_id}", headers=A, json={"value": "总监"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["undo"] is not None
    rows = [r for r in await _find(client, f"?subject={pid}") if r["id"] == title_id]
    assert [r["value"] for r in rows] == ["总监"]
    every = await _find(client, f"?subject={pid}&include_inactive=true")
    old = [r for r in every if r["id"] == title_id and r["state"] == "corrected"]
    assert [r["value"] for r in old] == ["经理"]


async def test_patch_state_verified_and_retracted(client: httpx.AsyncClient) -> None:
    """``{"state": "verified"}`` 证实待核实的；``{"state": "retracted"}`` 撤回，在用的里不见。"""
    pid, title_id, _ = await _seed(client)
    rumor = await _command(client, "memory.record", {
        "subject": pid, "predicate": "birthday", "value": "3 月 5 日",
        "provenance": "pending", "source_kind": "import", "source_ref": "vcard:1"})
    assert rumor["provenance"] == "pending"
    response = await client.patch(f"/v2/memory/{rumor['id']}", headers=A,
                                  json={"state": "verified"})
    assert response.status_code == 200 and response.json()["ok"] is True, response.text
    [phone] = [r for r in await _find(client, f"?subject={pid}") if r["id"] == rumor["id"]]
    assert phone["provenance"] == "verified"
    response = await client.patch(f"/v2/memory/{title_id}", headers=A,
                                  json={"state": "retracted"})
    assert response.status_code == 200 and response.json()["ok"] is True, response.text
    assert title_id not in {r["id"] for r in await _find(client, f"?subject={pid}")}
    every = await _find(client, f"?subject={pid}&include_inactive=true")
    assert {r["state"] for r in every if r["id"] == title_id} == {"retracted"}


async def test_delete_then_gone(client: httpx.AsyncClient) -> None:
    """验收 7（HTTP）：DELETE 后 GET 不见（连 ``include_inactive`` 也不见），再 DELETE 404。"""
    pid, title_id, city_id = await _seed(client)
    response = await client.delete(f"/v2/memory/{title_id}", headers=A)
    assert response.status_code == 200 and response.json()["ok"] is True, response.text
    every = await _find(client, f"?subject={pid}&include_inactive=true")
    assert [r["id"] for r in every] == [city_id]
    assert await _find(client, "?q=经理") == []
    again = await client.delete(f"/v2/memory/{title_id}", headers=A)
    assert again.status_code == 404


async def test_other_owner_isolated(client: httpx.AsyncClient) -> None:
    """验收 9（HTTP）：B 拿 A 的 id 改、证实、撤回、忘一律 404，也看不到；A 的数据原样。"""
    pid, title_id, city_id = await _seed(client)
    for body in ({"value": "总监"}, {"state": "verified"}, {"state": "retracted"}):
        response = await client.patch(f"/v2/memory/{title_id}", headers=B, json=body)
        assert response.status_code == 404, (body, response.text)
    assert (await client.delete(f"/v2/memory/{title_id}", headers=B)).status_code == 404
    assert await _find(client, f"?subject={pid}", headers=B) == []
    assert await _find(client, "?q=老张", headers=B) == []
    rows = await _find(client, f"?subject={pid}")
    assert {(r["id"], r["value"]) for r in rows} == {(title_id, "经理"), (city_id, "杭州")}


@pytest.mark.parametrize("body", [
    {}, {"value": "总监", "state": "verified"}, {"state": "active"}, {"state": "corrected"},
    {"value": 3}, {"value": "总监", "note": "多带的"}, {"value": None},
])
async def test_patch_bad_body_400(client: httpx.AsyncClient, body: dict[str, Any]) -> None:
    """请求体不合法 400：两者都给或都不给、状态不是 verified / retracted、类型不对、多带字段。"""
    _, title_id, _ = await _seed(client)
    response = await client.patch(f"/v2/memory/{title_id}", headers=A, json=body)
    assert response.status_code == 400, response.text
    [row] = [r for r in await _find(client) if r["id"] == title_id]
    assert (row["value"], row["state"]) == ("经理", "active")


async def test_bad_query_400(client: httpx.AsyncClient) -> None:
    """查询参数不合法 400（``limit`` 越界）。"""
    assert (await client.get("/v2/memory?limit=0", headers=A)).status_code == 400


async def test_disabled_404(world: Any) -> None:
    """开关关着：三个接口都 404。"""
    cfg = config()
    composer = Composer(cfg.v1.model_copy(update={"enabled": False}), server=cfg)
    composer.finish()  # 关着时什么都不接
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        assert (await http.get("/v2/memory", headers=A)).status_code == 404
        assert (await http.patch("/v2/memory/asr_x", headers=A,
                                 json={"value": "x"})).status_code == 404
        assert (await http.delete("/v2/memory/asr_x", headers=A)).status_code == 404
