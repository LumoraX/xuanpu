"""第一版的并行底座：组合根、按线分段的配置、开关、``/v2`` 自动挂载、控制面后端登记。"""

from __future__ import annotations

import base64
import logging
import pkgutil
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

import anyio
import httpx
import pytest

import server.api.v2
import server.api.v2._body as body_module
import server.composition
from server.api import create_app
from server.api.v2._body import MAX_JSON_BYTES, MAX_MULTIPART_BYTES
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


METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "PROPFIND", "BREW")
"""含 WebDAV 与自定义方法：/v2 兜底不按方法过滤。"""


async def test_v2_returns_404_when_disabled(client_disabled: httpx.AsyncClient) -> None:
    """开关关着时 /v2 下任何路径、任何方法都是 404；旧接口照常。"""
    for path in ("/v2", "/v2/", "/v2/forms", "/v2/does-not-exist", "/v2/commands/agenda.create_todo"):
        for method in METHODS:
            response = await client_disabled.request(method, path)
            assert response.status_code == 404, (method, path)
    body = (await client_disabled.request("TRACE", "/v2/forms")).json()
    assert body["error"]["code"] == "not_found"
    assert (await client_disabled.get("/healthz")).status_code == 200


async def test_unknown_method_and_path_404_when_enabled(
        client_enabled: httpx.AsyncClient) -> None:
    """开着时没有的路径、已有路径上没有的方法（含 TRACE 与自定义方法）都是 404。"""
    for method in ("TRACE", "PROPFIND", "BREW", "DELETE"):
        assert (await client_enabled.request(method, "/v2/forms",
                                             headers=OWNER)).status_code == 404
        assert (await client_enabled.request(method, "/v2/nope",
                                             headers=OWNER)).status_code == 404


async def test_disabled_compose_all_wires_nothing() -> None:
    """开关关着时不调任何组合模块、不接端口、不启动工作者。"""
    composer = compose_all(ServerConfig.model_validate(
        {**config_data(), **_models(), "v1": {"enabled": False}}))
    assert composer.ports() == {}
    started: list[str] = []

    async def worker() -> None:
        started.append("w")

    composer.add_worker("probe.worker", worker)
    async with composer.run():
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
    async with composer.run():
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
    composer = Composer(V1Config(enabled=False))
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
    assert len(lanes) == 13 and "core" in lanes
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
    """v1 开着时 models 可以省略；关着时必填。显式关掉开关的旧配置照常加载。"""
    assert enabled_config().models is None
    with pytest.raises(ValueError, match="models"):
        ServerConfig.model_validate({**config_data(), "v1": {"enabled": False}})
    legacy = ServerConfig.model_validate({**config_data(), **_models(), "v1": {"enabled": False}})
    assert legacy.v1.enabled is False and legacy.v1.test_auth is False


@pytest.mark.v1_on
def test_v1_on_by_default() -> None:
    """不写 v1 段时第一版开着，models 可以省略、测试认证关着（2026-12-02 主人定）。"""
    default = ServerConfig.model_validate(config_data())
    assert default.v1.enabled is True and default.v1.test_auth is False and default.models is None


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
    """选了没登记打开函数的后端：报错并说出已登记的后端。

    ``sqlite`` 已由单人存储线登记（``backends/sqlite.py``），这里用一个不存在的名字；配置的
    ``backend`` 是枚举，所以用 ``model_copy``（不校验）造出一个选了它的配置。
    """
    assert {"memory", "postgres", "sqlite"} <= set(registered_backends())
    with pytest.raises(ConfigError, match=r"'nonexistent'.*memory.*postgres.*sqlite"):
        opener_for("nonexistent")
    valid = ServerConfig.model_validate(config_data(enabled=True))
    config = valid.model_copy(update={
        "control_plane": valid.control_plane.model_copy(update={"backend": "nonexistent"})})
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


async def test_test_auth_only_from_this_machine(world: Any) -> None:
    """test_auth 开着也只认本机直连的请求：远端地址或经代理转发（带转发头）的请求 401。

    反向代理监听在 127.0.0.1 时，互联网来的请求在服务端看也是本机地址，所以带转发头的一律不认。
    """
    composer = compose_all(enabled_config(), modules=FAKES)
    app = create_app(world.platform, composer=composer)
    local = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
    remote = httpx.ASGITransport(app=app, client=("203.0.113.9", 5000))
    async with httpx.AsyncClient(transport=local, base_url="http://xuanpu") as http:
        assert (await http.get("/v2/forms", headers=OWNER)).status_code == 200
        for proxied in ({"X-Forwarded-For": "203.0.113.9"}, {"Forwarded": "for=203.0.113.9"},
                        {"X-Real-IP": "203.0.113.9"}):
            response = await http.get("/v2/forms", headers={**OWNER, **proxied})
            assert response.status_code == 401, proxied
    async with httpx.AsyncClient(transport=remote, base_url="http://xuanpu") as http:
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


async def test_content_length_over_cap_is_413(client_enabled: httpx.AsyncClient) -> None:
    """Content-Length 超过上限：不读请求体，413，标准错误信封。"""
    too_big = str(MAX_MULTIPART_BYTES + 1)
    response = await client_enabled.post(
        "/v2/commands/probe.attach_file", content=b"x",
        headers={**OWNER, "Content-Type": "multipart/form-data; boundary=b", "Content-Length": too_big})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    json_too_big = await client_enabled.post(
        "/v2/commands/probe.create_note", content=b"{}",
        headers={**OWNER, "Content-Type": "application/json",
                 "Content-Length": str(MAX_JSON_BYTES + 1)})
    assert json_too_big.status_code == 413


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    """分块送出，不带 Content-Length（分块传输）。"""
    for start in range(0, len(data), 64):
        yield data[start:start + 64]


async def test_streaming_cap_without_content_length(
        client_enabled: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """没写 Content-Length 时按实际收到的字节计数，超了就 413，上传的文件不留下。"""
    monkeypatch.setattr(body_module, "MAX_MULTIPART_BYTES", 300)
    monkeypatch.setattr(body_module, "MAX_JSON_BYTES", 50)
    multipart = (b"--b\r\nContent-Disposition: form-data; name=\"title\"\r\n\r\nx\r\n"
                 b"--b\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.txt\"\r\n"
                 b"Content-Type: text/plain\r\n\r\n" + b"y" * 1000 + b"\r\n--b--\r\n")
    response = await client_enabled.post(
        "/v2/commands/probe.attach_file", content=_chunks(multipart),
        headers={**OWNER, "Content-Type": "multipart/form-data; boundary=b"})
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    storage = client_enabled.composer.port(Storage)  # type: ignore[attr-defined]
    assert await storage.stored_blobs(scope_for("own_a")) == []
    json_body = await client_enabled.post(
        "/v2/commands/probe.create_note", content=_chunks(b'{"text": "' + b"z" * 200 + b'"}'),
        headers={**OWNER, "Content-Type": "application/json"})
    assert json_body.status_code == 413


async def test_bad_multipart_is_400_envelope(client_enabled: httpx.AsyncClient) -> None:
    """multipart 坏了、文件超过 8 个：400，标准错误信封。"""
    garbage = await client_enabled.post(
        "/v2/commands/probe.attach_file", content=b"--b\r\nnot a header line\r\n\r\n",
        headers={**OWNER, "Content-Type": "multipart/form-data; boundary=b"})
    assert garbage.status_code == 400
    assert garbage.json()["error"]["code"] == "invalid_request"
    files = [("file", (f"{i}.txt", b"x", "text/plain")) for i in range(9)]
    too_many = await client_enabled.post("/v2/commands/probe.attach_file", headers=OWNER,
                                         data={"title": "x"}, files=files)
    assert too_many.status_code == 400
    assert too_many.json()["error"]["code"] == "invalid_request"


def test_test_auth_only_on_loopback() -> None:
    """test_auth 只许在只监听本机时打开。"""
    for host in ("127.0.0.1", "::1", "localhost"):
        ServerConfig.model_validate(
            config_data(enabled=True, test_auth=True) | {"listen": {"host": host}})
    with pytest.raises(ValueError, match="test_auth"):
        ServerConfig.model_validate(
            config_data(enabled=True, test_auth=True) | {"listen": {"host": "0.0.0.0"}})  # noqa: S104
    ServerConfig.model_validate(config_data(enabled=True) | {"listen": {"host": "0.0.0.0"}})  # noqa: S104


async def test_test_auth_logs_warning(world: Any, caplog: pytest.LogCaptureFixture) -> None:
    """test_auth 开着时挂 /v2 记一条 WARNING；关着时不记。"""
    with caplog.at_level(logging.WARNING, logger="server.api.v2"):
        create_app(world.platform, composer=compose_all(enabled_config(), modules=FAKES))
    assert any("test_auth" in r.getMessage() and r.levelno == logging.WARNING
               for r in caplog.records)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="server.api.v2"):
        create_app(world.platform, composer=compose_all(enabled_config(test_auth=False),
                                                        modules=FAKES))
    assert not [r for r in caplog.records if "test_auth" in r.getMessage()]


def _ref(data: dict[str, Any]) -> Any:
    """从响应数据还原 BlobRef。"""
    from server.kernel.storage.ports import BlobRef

    return BlobRef(key=data["key"], size=data["size"], content_type=data["content_type"])


def test_v2_route_modules_are_discovered() -> None:
    """/v2 的路由模块按文件名自动发现，辅助模块 deps 不算。"""
    assert "server.api.v2.forms" in server.api.v2.route_modules()
    assert "server.api.v2.deps" not in server.api.v2.route_modules()


def test_resource_promised_command_bus_needs_no_gate() -> None:
    """命令总线由资源承诺时，登记了查询也不再要求 Gate。"""
    from contextlib import asynccontextmanager

    from pydantic import BaseModel

    from server.kernel.commands import CommandBus, QuerySpec
    from server.kernel.gate.ports import Gate

    async def handler(scope: Any, model: Any) -> Any:
        """占位处理函数。"""
        return {}

    @asynccontextmanager
    async def open_bus(config: ServerConfig) -> AsyncIterator[Any]:
        """占位资源，测试里不会真的打开。"""
        yield None

    composer = Composer(V1Config(enabled=False))
    composer.add_resource("bus", open_bus, provides=CommandBus)
    composer.register_query(QuerySpec(name="probe.q", params_model=BaseModel,
                                      handler=handler))
    composer.finish()
    assert Gate not in composer.ports()


# ---- overrides ----


class _Marker:
    """测试用的占位实现，只靠身份区分。"""


async def test_overrides_beat_provide_and_resource_provides(
        caplog: pytest.LogCaptureFixture) -> None:
    """overrides 先交出：模块的 provide 与资源的 provides 都被跳过，覆盖的实现胜出；资源照常打开。"""
    import sys
    import types
    from contextlib import asynccontextmanager

    forced, opened = _Marker(), []

    @asynccontextmanager
    async def factory(_cfg: ServerConfig) -> AsyncIterator[object]:
        """假资源：记下被打开，交出另一个实现。"""
        opened.append(True)
        yield _Marker()

    def compose(composer: Composer) -> None:
        """模块：同步交出 Notifier，并让资源交出 SecretVault。"""
        composer.provide(Notifier, _Marker())
        composer.add_resource("probe.res", factory, provides=SecretVault)

    mod = types.ModuleType("tests_fake_override_mod")
    mod.compose = compose  # type: ignore[attr-defined]
    sys.modules[mod.__name__] = mod
    try:
        with caplog.at_level(logging.DEBUG, logger="server.composition"):
            composer = compose_all(
                enabled_config(), modules=["tests.fakes.composition_without_notifier",
                                           mod.__name__],
                overrides={Notifier: forced, SecretVault: forced})
    finally:
        del sys.modules[mod.__name__]
    assert composer.port(Notifier) is forced and composer.port(SecretVault) is forced
    assert "已被 overrides 覆盖" in caplog.text
    assert SecretVault not in composer.promised_ports()


def test_overrides_do_not_hide_other_missing_ports() -> None:
    """没被覆盖的缺失端口仍报 MissingPort。"""
    with pytest.raises(MissingPort, match="Notifier") as info:
        compose_all(enabled_config(), modules=["tests.fakes.composition_without_notifier"],
                    overrides={SecretVault: MemorySecretVault()})
    assert info.value.missing == (Notifier,)
