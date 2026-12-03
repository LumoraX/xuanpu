"""``/v1/people`` 的开关 ``v1.memory.people_enabled``：默认关着与没挂一样（404），打开才可用。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from fastapi import FastAPI
from starlette.requests import Request

from server.api import create_app
from server.api.people import _people_switch
from server.composition import Composer
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.memory import MemorySection
from server.kernel.owner.identity import LoginSession, UserRecord
from server.kernel.owner.identity.config import IdentityConfig
from server.kernel.owner.identity.cookies import login_cookie_name, new_login_token
from server.kernel.owner.identity.service import IdentitySettings
from server.kernel.storage.controlplane import InMemoryControlPlane

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

BASE_URL = "https://xuanpu.example.com"


@pytest.fixture
async def login(world_opener: Any, local_sandboxes: Any) -> AsyncIterator[tuple[Any, dict[str, str]]]:
    """准备一个平台与一名已登录员工的请求头（含同源 CSRF 头）。"""
    settings = IdentitySettings.from_config(BASE_URL, IdentityConfig())
    world = await world_opener(
        store=InMemoryControlPlane(), sandboxes=local_sandboxes(), identity_settings=settings
    )
    await world.platform.reminders.close()
    await world.platform.identity.store.create_user(
        UserRecord(tenant_id="acme", user_id="usr_a", display_name="usr_a", created_at=time.time())
    )
    token, hashed = new_login_token()
    now = time.time()
    await world.platform.identity.store.create_login_session(
        LoginSession(
            token_hash=hashed,
            tenant_id="acme",
            user_id="usr_a",
            created_at=now,
            expires_at=now + 3600,
            last_seen_at=now,
        )
    )
    headers = {
        "Cookie": f"{login_cookie_name(settings.cookie_secure)}={token}",
        "X-Requested-By": "xuanpu",
        "Origin": BASE_URL,
    }
    try:
        yield world, headers
    finally:
        await world.platform.close()


def _client(app: FastAPI) -> httpx.AsyncClient:
    """不跑生命周期的进程内 HTTP 客户端。"""
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE_URL)


def test_memory_section_defaults() -> None:
    """三个字段的缺省：人物旧接口关着，实体一万、断言十万。"""
    section = MemorySection()
    assert section.people_enabled is False
    assert section.max_entities == 10_000
    assert section.max_assertions == 100_000


def test_memory_section_rejects_non_positive_limits() -> None:
    """上限至少是 1。"""
    with pytest.raises(ValueError, match="max_entities"):
        MemorySection(max_entities=0)
    with pytest.raises(ValueError, match="max_assertions"):
        MemorySection(max_assertions=0)


async def test_people_off_by_default_is_404(login: tuple[Any, dict[str, str]]) -> None:
    """不给组合根（开关关着）：带登录也 404，OAuth 回调与事项反查同样 404。"""
    world, headers = login
    async with _client(create_app(world.platform)) as client:
        listed = await client.get("/v1/people", headers=headers)
        assert listed.status_code == 404
        assert listed.json()["error"]["code"] == "not_found"
        callback = await client.get("/v1/people/google/callback")
        assert callback.status_code == 404
        matter = await client.get("/v1/workspace/items/m1/people", headers=headers)
        assert matter.status_code == 404


async def test_people_off_hides_before_auth(login: tuple[Any, dict[str, str]]) -> None:
    """关着时不先验登录：没登录也是 404，不泄露接口在不在。"""
    world, _ = login
    async with _client(create_app(world.platform)) as client:
        assert (await client.get("/v1/people")).status_code == 404


async def test_people_on_serves(login: tuple[Any, dict[str, str]]) -> None:
    """打开开关：照常可用，没登录照常 401；/v2 仍关着。"""
    world, headers = login
    composer = Composer(V1Config(enabled=False, memory=MemorySection(people_enabled=True)))
    async with _client(create_app(world.platform, composer=composer)) as client:
        listed = await client.get("/v1/people", headers=headers)
        assert listed.status_code == 200
        assert listed.json()["items"] == []
        assert (await client.get("/v1/people")).status_code == 401
        assert (await client.get("/v2/memory")).status_code == 404


async def test_switch_without_composer_raises() -> None:
    """应用上没有 ``v2_composer``：抛 ``RuntimeError``，不悄悄放行。"""
    request = Request({"type": "http", "app": FastAPI(), "headers": []})
    with pytest.raises(RuntimeError, match="v2_composer"):
        await _people_switch(request)
