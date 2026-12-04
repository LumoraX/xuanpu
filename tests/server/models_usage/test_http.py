"""``/v2/usage``、``/v2/models`` 四条接口测试（验收 2、6）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

from server.api import create_app
from server.composition import Composer, compose_all
from server.kernel.models.providers import ProviderEgress
from server.kernel.secrets import SecretVault
from tests.fakes.secrets import MemorySecretVault
from tests.server.models_usage.fake_provider import FakeEgress, FakeTurn
from tests.server.models_usage.test_commands import deny_model_calls
from tests.server.test_v1_wiring import config

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

MODULES = ["tests.server.models_usage.composition_fake_egress", "server.composition.usage",
           "tests.fakes.composition_filler"]
OWNER = {"X-Test-Owner": "own_a"}
SECRET = "sk-proj-SECRETVALUE9876"  # noqa: S105


def _composer() -> Composer:
    """开关开着的组合根，接假出口与内存保管库。"""
    composer = compose_all(config(), modules=MODULES)
    composer.provide_platform(SecretVault, MemorySecretVault())
    return composer


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关开着的应用。"""
    composer = _composer()
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


def _egress(http: httpx.AsyncClient) -> FakeEgress:
    """假出口。"""
    return cast("FakeEgress", http.composer.port(ProviderEgress))  # type: ignore[attr-defined]


async def test_provider_unconfigured_then_configured(client: httpx.AsyncClient) -> None:
    """先未配置；设成功后响应与查询里只有 key_hint，没有密钥原文。"""
    first = await client.get("/v2/models/provider", headers=OWNER)
    assert first.status_code == 200 and first.json()["configured"] is False
    put = await client.put("/v2/models/key", headers=OWNER, json={
        "provider": "openai", "api_key": SECRET, "models": {"fast": "gpt-5-mini"}})
    assert put.status_code == 200, put.text
    assert put.json()["undo"]["undo_id"] and put.json()["key_hint"].endswith(SECRET[-4:])
    got = await client.get("/v2/models/provider", headers=OWNER)
    assert got.json()["configured"] is True
    assert SECRET not in put.text and SECRET not in got.text


async def test_bad_key_is_422_and_nothing_stored(client: httpx.AsyncClient) -> None:
    """服务商拒绝密钥：422 key_invalid，什么都没存。"""
    _egress(client).script.append(FakeTurn(error="auth"))
    bad = await client.put("/v2/models/key", headers=OWNER,
                           json={"provider": "openai", "api_key": SECRET})
    assert bad.status_code == 422
    assert bad.json() == {"error": {"code": "key_invalid", "message": "密钥无效"}}
    assert SECRET not in bad.text
    assert (await client.get("/v2/models/provider", headers=OWNER)).json()["configured"] is False


async def test_provider_unavailable_is_503(client: httpx.AsyncClient) -> None:
    """服务商出错：503 provider_unavailable。"""
    _egress(client).script.extend([FakeTurn(error="server"), FakeTurn(error="server")])
    down = await client.put("/v2/models/key", headers=OWNER,
                            json={"provider": "openai", "api_key": SECRET})
    assert down.status_code == 503 and down.json()["error"]["code"] == "provider_unavailable"


async def test_key_body_is_strict(client: httpx.AsyncClient) -> None:
    """多余字段 400。"""
    response = await client.put("/v2/models/key", headers=OWNER,
                                json={"provider": "openai", "api_key": SECRET, "x": 1})
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_request"


async def test_usage_shape_and_cap(client: httpx.AsyncClient) -> None:
    """上限设、去；用量全部键在；月份不合法 400。"""
    put = await client.put("/v2/usage/cap", headers=OWNER, json={"amount": 10, "unit": "usd"})
    assert put.status_code == 200, put.text
    assert put.json()["cap"]["amount"] == "10" and put.json()["undo"]["undo_id"]
    usage = (await client.get("/v2/usage", headers=OWNER)).json()
    assert set(usage) >= {"month", "timezone", "state", "cap", "totals", "by_purpose",
                          "search", "by_day", "priced"}
    assert set(usage["by_purpose"]) == {"owner_task", "proactive", "verification",
                                        "artisan", "onboarding", "indexing"}
    assert (await client.get("/v2/usage?month=2026-13", headers=OWNER)).status_code == 400
    extra = await client.put("/v2/usage/cap", headers=OWNER, json={"amount": 1, "bogus": 1})
    assert extra.status_code == 400
    cleared = await client.put("/v2/usage/cap", headers=OWNER, json={"amount": None})
    assert cleared.status_code == 200
    assert (await client.get("/v2/usage", headers=OWNER)).json()["cap"] is None


async def test_missing_amount_is_400_and_keeps_cap(client: httpx.AsyncClient) -> None:
    """漏写 amount：400，已有上限不被悄悄去掉；明确 null 才去掉。"""
    await client.put("/v2/usage/cap", headers=OWNER, json={"amount": 10, "unit": "usd"})
    for body in ({}, {"unit": "usd"}):
        response = await client.put("/v2/usage/cap", headers=OWNER, json=body)
        assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_request"
    assert (await client.get("/v2/usage", headers=OWNER)).json()["cap"] is not None


async def test_base_url_refused_and_key_required_are_422(client: httpx.AsyncClient) -> None:
    """地址不过出口检查、云上兼容接口没给密钥：都是 422，带各自的错误码。"""
    refused = await client.put("/v2/models/key", headers=OWNER, json={
        "provider": "openai_compatible", "api_key": SECRET, "base_url": "http://llm.example/v1",
        "models": {"balanced": "m"}})
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "base_url_refused"
    assert SECRET not in refused.text
    needed = await client.put("/v2/models/key", headers=OWNER, json={
        "provider": "openai_compatible", "base_url": "https://llm.example/v1",
        "models": {"balanced": "m"}})
    assert needed.status_code == 422 and needed.json()["error"]["code"] == "key_required"


async def test_invalid_cap_is_422(client: httpx.AsyncClient) -> None:
    """金额或提醒比例不合法：422 invalid_cap。"""
    for body in ({"amount": -5}, {"amount": 5, "near_ratio": 1.5}):
        response = await client.put("/v2/usage/cap", headers=OWNER, json=body)
        assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_cap"


async def test_unpriced_conflicts_are_409(client: httpx.AsyncClient) -> None:
    """没价格的模型配美元上限：409 cap_refused；有美元上限再换没价格的模型：409 unpriced_model。"""
    compatible = {"provider": "openai_compatible", "api_key": SECRET,
                  "base_url": "https://llm.example/v1", "models": {"balanced": "mystery"}}
    assert (await client.put("/v2/models/key", headers=OWNER, json=compatible)).status_code == 200
    usd = await client.put("/v2/usage/cap", headers=OWNER, json={"amount": 5, "unit": "usd"})
    assert usd.status_code == 409 and usd.json()["error"]["code"] == "cap_refused"
    assert (await client.put("/v2/models/key", headers=OWNER,
                             json={"provider": "openai", "api_key": SECRET})).status_code == 200
    assert (await client.put("/v2/usage/cap", headers=OWNER,
                             json={"amount": 5, "unit": "usd"})).status_code == 200
    back = await client.put("/v2/models/key", headers=OWNER, json=compatible)
    assert back.status_code == 409 and back.json()["error"]["code"] == "unpriced_model"


async def test_cap_near_ratio_kept_when_omitted(client: httpx.AsyncClient) -> None:
    """PUT 上限不带 near_ratio：沿用已有的比例。"""
    await client.put("/v2/usage/cap", headers=OWNER, json={"amount": 10, "near_ratio": 0.6})
    put = await client.put("/v2/usage/cap", headers=OWNER, json={"amount": 30})
    assert put.status_code == 200 and put.json()["cap"]["near_ratio"] == "0.6"


async def test_v2_closed_is_404(world: Any) -> None:
    """开关关着：四条都是 404。"""
    transport = httpx.ASGITransport(app=create_app(world.platform))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        for method, path in [("GET", "/v2/usage"), ("PUT", "/v2/usage/cap"),
                             ("PUT", "/v2/models/key"), ("GET", "/v2/models/provider")]:
            assert (await http.request(method, path, headers=OWNER, json={})).status_code == 404


async def test_call_denied_is_409_and_bad_request_is_422(
        client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """服务商不接受请求：422 invalid_config；闸门不放行验证调用：409 call_denied。"""
    _egress(client).script.append(FakeTurn(error="invalid_request"))
    bad = await client.put("/v2/models/key", headers=OWNER,
                           json={"provider": "openai", "api_key": SECRET})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_config"
    deny_model_calls(client.composer, monkeypatch)  # type: ignore[attr-defined]
    denied = await client.put("/v2/models/key", headers=OWNER,
                              json={"provider": "openai", "api_key": SECRET})
    assert denied.status_code == 409 and denied.json()["error"]["code"] == "call_denied"
    assert SECRET not in denied.text
