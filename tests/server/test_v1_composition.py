"""第一版的并行底座：组合根、按线分段的配置、开关、``/v2`` 自动挂载、控制面后端登记。"""

from __future__ import annotations

import base64
import pkgutil
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import pytest

import server.api.v2
import server.composition
from server.api import create_app
from server.bootstrap import _stores, register_control_plane_backend
from server.composition import Composer, MissingPort, compose_all
from server.kernel.config import ConfigError, ServerConfig, parse_config
from server.kernel.config_sections import LANES, V1Config
from server.kernel.notify.ports import Notifier
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane.backends import opener_for, registered_backends
from server.kernel.storage.ports import Storage
from tests.fakes.scope import scope_for
from tests.fakes.secrets import MemorySecretVault

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

KEY = base64.b64encode(b"k" * 32).decode()
FAKES = ["tests.fakes.composition", "tests.fakes.composition_probe"]
OWNER = {"X-Test-Owner": "own_a"}


def config_data(**v1: Any) -> dict[str, Any]:
    """不带 ``models`` 段的配置；``v1`` 段按参数给。"""
    return {"data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
            "master_keys": {"k1": KEY}, "primary_master_key": "k1", "v1": v1}


def enabled_config(**v1: Any) -> ServerConfig:
    """第一版开着、测试认证开着的配置。"""
    return ServerConfig.model_validate(config_data(**({"enabled": True, "test_auth": True} | v1)))


@pytest.fixture
async def client_disabled(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关关着（``create_app`` 不给组合根）的应用。"""
    transport = httpx.ASGITransport(app=create_app(world.platform))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        yield http


@pytest.fixture
async def client_enabled(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关开着、全部端口接上假实现、登记了探针命令的应用。"""
    composer = compose_all(enabled_config(), modules=FAKES)
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


# ---- 开关 ----


async def test_v2_returns_404_when_disabled(client_disabled: httpx.AsyncClient) -> None:
    """开关关着时 /v2 下任何路径、任何方法都是 404；旧接口照常。"""
    for path in ("/v2", "/v2/forms", "/v2/does-not-exist", "/v2/commands/agenda.create_todo"):
        assert (await client_disabled.get(path)).status_code == 404
        assert (await client_disabled.post(path)).status_code == 404
        assert (await client_disabled.delete(path)).status_code == 404
    assert (await client_disabled.get("/healthz")).status_code == 200


async def test_disabled_compose_all_wires_nothing() -> None:
    """开关关着时不调任何组合模块、不接端口、不启动工作者。"""
    composer = compose_all(ServerConfig.model_validate({**config_data(), **_models()}))
    assert composer.ports() == {}
    started: list[str] = []

    async def worker() -> None:
        started.append("w")

    composer.add_worker("probe.worker", worker)
    async with composer.run_workers():
        await anyio.sleep(0)
    assert started == []


async def test_workers_run_when_enabled() -> None:
    """开关开着时工作者随应用启动，退出时被取消。"""
    composer = compose_all(enabled_config(), modules=FAKES)
    started = anyio.Event()
    cancelled: list[bool] = []

    async def worker() -> None:
        started.set()
        try:
            await anyio.sleep_forever()
        except anyio.get_cancelled_exc_class():
            cancelled.append(True)
            raise

    composer.add_worker("probe.worker", worker)
    async with composer.run_workers():
        with anyio.fail_after(2):
            await started.wait()
    assert cancelled == [True]


# ---- 组合根 ----


def test_missing_port_names_it() -> None:
    """少接一个端口时启动失败，错误信息说出端口名。"""
    with pytest.raises(MissingPort, match="Notifier") as info:
        compose_all(enabled_config(), modules=["tests.fakes.composition_without_notifier"])
    assert info.value.missing == (Notifier,)


def test_enabled_without_any_port_names_every_missing_one() -> None:
    """开关开着却什么都没接：说出 /v2 要的每一个端口。"""
    with pytest.raises(MissingPort, match="Gate、ScopeIssuer、Storage"):
        compose_all(enabled_config(), modules=[])


def test_provide_twice_raises_and_secret_vault_is_a_port() -> None:
    """同一端口不能接两次；密钥库作为端口登记进组合根。"""
    composer = Composer(V1Config())
    composer.provide(SecretVault, MemorySecretVault())
    with pytest.raises(ValueError, match="SecretVault"):
        composer.provide(SecretVault, MemorySecretVault())
    full = compose_all(enabled_config(), modules=FAKES)
    assert isinstance(full.port(SecretVault), MemorySecretVault)


def test_config_section_per_lane() -> None:
    """``config_section`` 取 v1 里这条线的段；不认识的线名报错。"""
    composer = compose_all(enabled_config(), modules=FAKES)
    assert composer.config_section("agenda") is composer.v1.agenda
    with pytest.raises(KeyError, match="nope"):
        composer.config_section("nope")


def test_every_lane_has_composition_and_config_section() -> None:
    """每条有后端的线都有组合模块与配置段，且组合模块都有 compose。"""
    lanes = set(LANES)
    assert len(lanes) == 12
    modules = {m.name for m in pkgutil.iter_modules(server.composition.__path__)}
    assert modules >= lanes
    assert set(V1Config.model_fields) >= lanes | {"enabled", "test_auth"}
    for lane in lanes:
        assert callable(__import__(f"server.composition.{lane}", fromlist=["compose"]).compose)


# ---- 配置 ----


def _models() -> dict[str, Any]:
    """一段合法的 models。"""
    return {"models": {"base_url": "http://gw/v1", "api_key": "k",
                       "tiers": {t: {"model": t} for t in ("fast", "balanced", "deep")}}}


def test_models_optional_only_when_v1_enabled() -> None:
    """v1 开着时 models 可以省略；关着时必填。旧配置不写 v1 照常加载，开关默认关。"""
    assert enabled_config().models is None
    with pytest.raises(ValueError, match="models"):
        ServerConfig.model_validate(config_data())
    legacy = ServerConfig.model_validate({**config_data(), **_models()} | {"v1": {}})
    assert legacy.v1.enabled is False and legacy.v1.test_auth is False


def test_v1_section_rejects_typos() -> None:
    """v1 段与各线段拼错的键都报错。"""
    text = "data_dir: /x\nroot_key_hash: " + "a" * 64 + f"\nmaster_keys: {{k1: {KEY}}}\n"
    text += "primary_master_key: k1\nv1:\n  enabled: true\n  agenda: {nope: 1}\n"
    with pytest.raises(ConfigError, match="nope"):
        parse_config(text, variables={})


def test_sqlite_control_plane_config() -> None:
    """控制面后端可选 sqlite；路径缺省在数据目录下，给了必须是绝对路径。"""
    config = ServerConfig.model_validate(
        {**config_data(enabled=True), "control_plane": {"backend": "sqlite"}})
    assert config.control_plane.sqlite.resolve(config.data_dir).as_posix() == (
        "/var/lib/xuanpu/xuanpu.db")
    with pytest.raises(ValueError, match="绝对路径"):
        ServerConfig.model_validate({**config_data(enabled=True), "control_plane": {
            "backend": "sqlite", "sqlite": {"path": "rel.db"}}})


# ---- 控制面后端登记 ----


async def test_unknown_control_plane_backend_fails_clearly() -> None:
    """选了没登记打开函数的后端：报错并说出已登记的后端。"""
    assert {"memory", "postgres"} <= set(registered_backends())
    with pytest.raises(ConfigError, match=r"'sqlite'.*memory.*postgres"):
        opener_for("sqlite")
    config = ServerConfig.model_validate(
        {**config_data(enabled=True), "control_plane": {"backend": "sqlite"}})
    async with AsyncExitStack() as stack:
        with pytest.raises(ConfigError, match="已登记的有"):
            await _stores(stack, config)


async def test_memory_backend_opens_through_registry() -> None:
    """内存后端经登记表打开；同名再登记报错。"""
    config = ServerConfig.model_validate({**config_data(), **_models()})
    async with AsyncExitStack() as stack:
        control, identity = await _stores(stack, config)
    assert control is not None and identity is not None
    with pytest.raises(ValueError, match="memory"):
        register_control_plane_backend("memory", opener_for("memory"))


# ---- /v2 的命令总线接口 ----


async def test_forms_endpoint_lists_registered_commands(
        client_enabled: httpx.AsyncClient) -> None:
    """GET /v2/forms 列出登记的命令的表单，按语言渲染；文件字段是 file 控件。"""
    response = await client_enabled.get("/v2/forms", params={"locale": "en"}, headers=OWNER)
    assert response.status_code == 200
    forms = {f["command"]: f for f in response.json()["forms"]}
    assert set(forms) == {"probe.attach_file", "probe.create_note"}
    assert forms["probe.create_note"]["title"] == "Probe"
    kinds = {f["name"]: f["kind"] for f in forms["probe.attach_file"]["fields"]}
    assert kinds == {"title": "text", "file": "file"}
    bad = await client_enabled.get("/v2/forms", params={"locale": "fr"}, headers=OWNER)
    assert bad.status_code == 400


async def test_v2_needs_test_owner_header(client_enabled: httpx.AsyncClient) -> None:
    """没带 X-Test-Owner 时 401；未知 /v2 路径 404。"""
    assert (await client_enabled.get("/v2/forms")).status_code == 401
    assert (await client_enabled.get("/v2/nope", headers=OWNER)).status_code == 404


async def test_test_auth_off_means_401(world: Any) -> None:
    """test_auth 关着时，带了请求头也是 401（真的登录归 L1）。"""
    composer = compose_all(enabled_config(test_auth=False), modules=FAKES)
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        assert (await http.get("/v2/forms", headers=OWNER)).status_code == 401


async def test_json_command_runs_through_bus(client_enabled: httpx.AsyncClient) -> None:
    """JSON 请求体的命令经命令总线执行，返回 CommandResult；入参不合法 ok=False。"""
    response = await client_enabled.post("/v2/commands/probe.create_note",
                                         json={"text": "买菜", "count": 2}, headers=OWNER)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["data"] == {"owner": "own_a", "text": "买菜", "count": 2}
    assert set(body) == {"ok", "data", "undo", "decision_id", "reason"}
    invalid = await client_enabled.post("/v2/commands/probe.create_note", json={},
                                        headers=OWNER)
    assert invalid.status_code == 200 and invalid.json()["ok"] is False


async def test_unknown_command_is_404(client_enabled: httpx.AsyncClient) -> None:
    """没登记的命令与查询 404，不是 500。"""
    response = await client_enabled.post("/v2/commands/agenda.nope", json={}, headers=OWNER)
    assert response.status_code == 404
    assert (await client_enabled.get("/v2/queries/agenda.nope", headers=OWNER)).status_code == 404


async def test_multipart_command_receives_blob_ref(client_enabled: httpx.AsyncClient) -> None:
    """含 file 字段的命令收 multipart：文件存进主人名下的 BlobStore，处理函数收到 BlobRef。"""
    response = await client_enabled.post(
        "/v2/commands/probe.attach_file", headers=OWNER, data={"title": "合同"},
        files={"file": ("contract.txt", "你好".encode(), "text/plain")})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    data = body["data"]
    assert data["is_blob_ref"] is True
    assert (data["title"], data["content"], data["content_type"]) == ("合同", "你好", "text/plain")
    assert data["size"] == len("你好".encode())
    composer: Composer = client_enabled.composer  # type: ignore[attr-defined]
    storage = composer.port(Storage)
    stored = await storage.blobs.get(scope_for("own_a"), _ref(data))
    assert stored == "你好".encode()


async def test_multipart_failed_command_discards_upload(
        client_enabled: httpx.AsyncClient) -> None:
    """命令没办成时，这次上传的文件被删掉；文件字段给了文本报 400。"""
    composer: Composer = client_enabled.composer  # type: ignore[attr-defined]
    storage = composer.port(Storage)
    response = await client_enabled.post(
        "/v2/commands/probe.attach_file", headers=OWNER, data={"title": "x", "extra": "1"},
        files={"file": ("a.txt", b"abc", "text/plain")})
    assert response.json()["ok"] is False
    assert await storage.stored_blobs(scope_for("own_a")) == []
    text_as_file = await client_enabled.post(
        "/v2/commands/probe.attach_file", headers=OWNER,
        data={"title": "x", "file": "not a file"}, files={"other": ("b.txt", b"b")})
    assert text_as_file.status_code == 400


async def test_query_endpoint(client_enabled: httpx.AsyncClient) -> None:
    """GET /v2/queries/{name} 把查询串当参数，交回查询结果。"""
    response = await client_enabled.get("/v2/queries/probe.notes", params={"prefix": "买"},
                                        headers=OWNER)
    assert response.status_code == 200
    assert response.json() == {"data": {"owner": "own_a", "prefix": "买"}}


def _ref(data: dict[str, Any]) -> Any:
    """从响应数据还原 BlobRef。"""
    from server.kernel.storage.ports import BlobRef

    return BlobRef(key=data["key"], size=data["size"], content_type=data["content_type"])


def test_v2_route_modules_are_discovered() -> None:
    """/v2 的路由模块按文件名自动发现，辅助模块 deps 不算。"""
    assert "server.api.v2.forms" in server.api.v2.route_modules()
    assert "server.api.v2.deps" not in server.api.v2.route_modules()
