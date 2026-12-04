"""组合模块 ``relation_map``（与 ``memory`` 的段开关）：接线、HTTP 与关着时零影响（N5 设计稿 6.1 第 11、15 条）。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import yaml

from server.api import create_app
from server.composition import compose_all
from server.contexts.memory.api import MemoryApi
from server.contexts.memory.application.service import MemoryService
from server.kernel.models.ports import Embedder
from server.kernel.storage.vector import VectorIndex
from tests.fakes.models import FakeEmbedder
from tests.server.test_v2_wiring import FILLER, config, handler_names

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.composition import Composer

MODULES = ["server.composition.memory", "server.composition.relation_map", FILLER]
A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}
CONTEXT_YAML = Path(__file__).resolve().parents[4] / "server/contexts/memory/context.yaml"
DECLARED = yaml.safe_load(CONTEXT_YAML.read_text(encoding="utf-8"))["v2"]


def _composed(*, v2: bool = True, on: bool = True) -> Composer:
    """记忆与本线组合模块加补齐模块。"""
    return compose_all(config(v2=v2, relation_map=on), modules=MODULES)


@pytest.mark.parametrize(("v2", "on"), [(False, True), (True, False)])
def test_off_registers_nothing(v2: bool, on: bool) -> None:
    """第二版关或段关：没有本线命令、查询、处理器、迁移集合、导出；记忆服务没有投影。"""
    composer = _composed(v2=v2, on=on)
    assert not set(composer.commands()) & set(DECLARED["commands"])
    assert not set(composer.queries()) & set(DECLARED["queries"])
    assert "memory.vector_index" not in handler_names(composer)
    assert "memory_vector" not in composer.migration_sets()
    # 向量的注销不看段：开过又关的主人照样删干净
    assert "memory_vector" in [e.name for e in composer.exportables()]
    service = composer.port(MemoryApi)
    assert isinstance(service, MemoryService) and service.projection is None


def test_on_matches_context_yaml() -> None:
    """段开着：登记的与 context.yaml 的 v2 段一致；交出向量化与向量索引；投影与语义索引接好。"""
    composer = _composed()
    assert set(DECLARED["commands"]) <= set(composer.commands())
    assert set(DECLARED["queries"]) <= set(composer.queries())
    subscribed = {b.type for b in composer._events if b.name == "memory.vector_index"}
    assert subscribed == set(DECLARED["subscribes"])
    assert DECLARED["migration_set"] in composer.migration_sets()
    assert "memory_vector" in [e.name for e in composer.exportables()]
    assert composer.provided(Embedder) and composer.provided(VectorIndex)
    service = composer.port(MemoryApi)
    assert isinstance(service, MemoryService)
    assert service.projection is not None and service.semantic_search is not None


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """段开着、接了真记忆的应用。"""
    # 保管库是应用启动时才打开的资源：HTTP 用例里向量化换成不可用的假实现
    composer = compose_all(config(v2=True), modules=MODULES,
                           overrides={Embedder: FakeEmbedder(available=False)})
    app = create_app(world.platform, composer=composer)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://xuanpu") as http:
        yield http


async def _command(http: httpx.AsyncClient, name: str, payload: dict[str, Any],
                   headers: dict[str, str] = A) -> dict[str, Any]:
    """经「更多」的命令接口办一件事。"""
    response = await http.post(f"/v2/commands/{name}", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()["data"]
    return data


async def test_http_shapes_and_isolation(client: httpx.AsyncClient) -> None:
    """三条 GET 的形状；两个都给或都不给 400；别的主人看不到。"""
    zhou = (await _command(client, "memory.create_entity", {"kind": "person", "name": "老周"}))
    li = (await _command(client, "memory.create_entity", {"kind": "person", "name": "老李"}))
    await _command(client, "memory.link", {"subject_id": zhou["id"], "predicate": "rel.friend",
                                           "object_id": li["id"]})
    await _command(client, "memory.record", {"subject": li["id"], "predicate": "city",
                                             "value": "北京"})
    await _command(client, "memory.record", {"subject": li["id"], "predicate": "city",
                                             "value": "上海"})
    related = await client.get("/v2/memory/related", headers=A, params={"q": "老周"})
    assert related.status_code == 200, related.text
    body = related.json()
    assert body["semantic"] == "text"
    assert [(r["object_name"], r["hops"], r["label"]) for r in body["relations"]] == [
        ("老李", 1, {"trust": "owner"})]
    assert body["relations"][0]["relation_id"].startswith("rln_")
    for params in ({}, {"q": "老周", "entity_id": zhou["id"]}):
        assert (await client.get("/v2/memory/related", headers=A, params=params)).status_code \
            == 400
    ctr = (await client.get("/v2/memory/contradictions", headers=A)).json()["contradictions"]
    assert len(ctr) == 1 and ctr[0]["subject_name"] == "老李"
    assert {a["value"] for a in ctr[0]["assertions"]} == {"北京", "上海"}
    semantic = (await client.get("/v2/memory/semantic", headers=A)).json()
    assert semantic["mode"] == "text" and semantic["reason"] == "unavailable"
    assert (await client.get("/v2/memory/related", headers=B,
                             params={"entity_id": zhou["id"]})).json()["relations"] == []
    assert (await client.get("/v2/memory/contradictions", headers=B)).json() == {
        "contradictions": []}
    other = await client.post("/v2/commands/memory.resolve_contradiction", headers=B,
                              json={"contradiction_id": ctr[0]["id"]})
    assert other.status_code == 404


async def test_http_off_404(world: Any) -> None:
    """段关着：三条都 404。"""
    app = create_app(world.platform, composer=_composed(on=False))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://xuanpu") as http:
        for path in ("/v2/memory/related?q=x", "/v2/memory/contradictions",
                     "/v2/memory/semantic"):
            assert (await http.get(path, headers=A)).status_code == 404, path
