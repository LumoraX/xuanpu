"""``/v2/files`` 与 ``/v2/artifacts``：字节与下载头、取旧版、成果形状、主人隔离、已删 404、开关关着 404。"""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx
import pytest

from server.api import create_app
from server.composition import Composer, compose_all
from server.contexts.vault.api import VaultApi, VaultArtifacts
from server.contexts.workshop.application.ports import JobExecutor
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.scope import OWNER_LABEL
from tests.server.workshop.support import A, ScriptedExecutor

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

KEY = base64.b64encode(b"k" * 32).decode()
HA = {"X-Test-Owner": "own_a"}
HB = {"X-Test-Owner": "own_b"}
NAME = "周报 \"终版\".md"


def _config(enabled: bool = True) -> ServerConfig:
    """第一版开关可调、测试认证开着的配置（关着时只改开关，``models`` 段照旧不给）。"""
    cfg = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True}})
    if enabled:
        return cfg
    return cfg.model_copy(update={"v1": cfg.v1.model_copy(update={"enabled": False})})


def _composer(enabled: bool = True) -> Composer:
    """工坊真接线 + 补齐的假端口；执行器用脚本化的（这里不跑派工）。"""
    modules = ["server.composition.workshop", "tests.fakes.composition_filler"]
    return compose_all(_config(enabled), modules=modules if enabled else None,
                       overrides={JobExecutor: ScriptedExecutor()})


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关开着的应用。"""
    composer = _composer()
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


async def _seed(composer: Composer) -> tuple[str, str]:
    """A 有一个两版的文件与一份成果；返回 (文件 id, 成果 id)。"""
    vault = composer.port(VaultApi)
    ref = await vault.store(A, NAME, b"v1", "text/markdown", label=OWNER_LABEL)
    await vault.store(A, NAME, b"v2 longer", "text/markdown", label=OWNER_LABEL, file_id=ref.id)
    art = await composer.port(VaultArtifacts).store_artifact(
        A, "图.png", b"\x89PNG", "image/png", label=OWNER_LABEL, job_id="job_1",
        artisan_id="report", commission_id="com_1")
    return ref.id, art.id


async def test_http_file_bytes_and_headers(client: httpx.AsyncClient) -> None:
    """最新版的字节、Content-Type 与中文名的 Content-Disposition；?version=1 取旧版。"""
    file_id, _ = await _seed(client.composer)  # type: ignore[attr-defined]
    latest = await client.get(f"/v2/files/{file_id}", headers=HA)
    assert latest.status_code == 200 and latest.content == b"v2 longer"
    assert latest.headers["content-type"].startswith("text/markdown")
    assert latest.headers["content-disposition"] == (
        f"attachment; filename*=UTF-8''{quote(NAME, safe='')}")
    assert "%E5%91%A8%E6%8A%A5" in latest.headers["content-disposition"]
    old = await client.get(f"/v2/files/{file_id}?version=1", headers=HA)
    assert old.status_code == 200 and old.content == b"v1"
    assert (await client.get(f"/v2/files/{file_id}?version=9", headers=HA)).status_code == 404
    assert (await client.get(f"/v2/files/{file_id}?version=0", headers=HA)).status_code == 400


async def test_http_artifact_shape(client: httpx.AsyncClient) -> None:
    """成果的形状：字段齐全、时间是 ISO、版本列表。"""
    _, artifact_id = await _seed(client.composer)  # type: ignore[attr-defined]
    body = (await client.get(f"/v2/artifacts/{artifact_id}", headers=HA)).json()
    assert set(body) == {"id", "file_id", "version", "name", "content_type", "job_id",
                         "commission_id", "artisan_id", "created_at", "versions"}
    assert body["id"] == artifact_id and body["name"] == "图.png"
    assert body["content_type"] == "image/png" and body["job_id"] == "job_1"
    assert body["commission_id"] == "com_1" and body["artisan_id"] == "report"
    assert "T" in body["created_at"]
    assert body["versions"] == [{"version": 1, "name": "图.png", "content_type": "image/png",
                                 "size": 4}]
    raw = await client.get(f"/v2/files/{body['file_id']}", headers=HA)
    assert raw.content == b"\x89PNG"


async def test_http_other_owner_404(client: httpx.AsyncClient) -> None:
    """主人 B 拿 A 的文件与成果一律 404；没有的 id 也一样。"""
    file_id, artifact_id = await _seed(client.composer)  # type: ignore[attr-defined]
    assert (await client.get(f"/v2/files/{file_id}", headers=HB)).status_code == 404
    assert (await client.get(f"/v2/files/{file_id}?version=1", headers=HB)).status_code == 404
    assert (await client.get(f"/v2/artifacts/{artifact_id}", headers=HB)).status_code == 404
    assert (await client.get("/v2/files/fil_nope", headers=HA)).status_code == 404
    assert (await client.get("/v2/artifacts/art_nope", headers=HA)).status_code == 404


async def test_http_deleted_404(client: httpx.AsyncClient) -> None:
    """删掉的文件与它上面的成果都 404（撤回删除之前读不到）。"""
    composer: Composer = client.composer  # type: ignore[attr-defined]
    file_id, artifact_id = await _seed(composer)
    bus = composer.port(CommandBus)
    info = await composer.port(VaultArtifacts).artifact(A, artifact_id)
    for target in (file_id, info.file_id):
        done = await bus.dispatch(A, "vault.delete_file", {"file_id": target})
        assert done.ok, done.reason
    assert (await client.get(f"/v2/files/{file_id}", headers=HA)).status_code == 404
    assert (await client.get(f"/v2/artifacts/{artifact_id}", headers=HA)).status_code == 404


async def test_v2_off_404(world: Any) -> None:
    """开关关着：两条接口都是 404。"""
    composer = _composer(enabled=False)
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        assert (await http.get("/v2/files/fil_1", headers=HA)).status_code == 404
        assert (await http.get("/v2/artifacts/art_1", headers=HA)).status_code == 404
