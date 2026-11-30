"""``POST /v2/commands/{name}`` 的 JSON 请求体里的文件引用：只能指向调用者 ``uploads/`` 下的文件。"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api import create_app
from server.composition import compose_all
from server.kernel.config import ServerConfig
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import Storage
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

KEY = base64.b64encode(b"k" * 32).decode()
OWNER = {"X-Test-Owner": "own_a"}


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关开着、全部端口接假实现、登记了探针命令的应用。"""
    config = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True}})
    composer = compose_all(config, modules=["tests.fakes.composition",
                                            "tests.fakes.composition_probe"])
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


async def test_json_ref_to_own_upload_is_accepted(client: httpx.AsyncClient) -> None:
    """先经 multipart 上传，再在 JSON 里引用这个 key：照常交给处理函数。"""
    uploaded = await client.post("/v2/commands/probe.attach_file", headers=OWNER,
                                 data={"title": "a"}, files={"file": ("a.txt", b"hi")})
    ref = {k: uploaded.json()["data"][k] for k in ("key", "size", "content_type")}
    assert ref["key"].startswith("uploads/")
    again = await client.post("/v2/commands/probe.attach_file", headers=OWNER,
                              json={"title": "b", "file": ref})
    assert again.status_code == 200 and again.json()["data"]["content"] == "hi"


@pytest.mark.parametrize("key", ["notes/secret.txt", "uploads/", "uploads/../notes/x",
                                 "uploads//x", "Uploads/x", "/uploads/x"])
async def test_json_ref_outside_uploads_is_400(client: httpx.AsyncClient, key: str) -> None:
    """引用 uploads/ 以外（或带 .. 与空段）的 key：400，处理函数读不到那个对象。"""
    storage = client.composer.port(Storage)  # type: ignore[attr-defined]
    await storage.blobs.put(scope_for("own_a"), "notes/secret.txt", b"secret",
                            content_type="text/plain", label=OWNER_LABEL)
    response = await client.post("/v2/commands/probe.attach_file", headers=OWNER, json={
        "title": "x", "file": {"key": key, "size": 6, "content_type": "text/plain"}})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"
