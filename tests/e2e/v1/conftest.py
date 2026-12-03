"""第一版端到端场景的夹具：真组合、真 SQLite 数据目录、经 ASGI 走 HTTP（Task 7）。

``V1World`` 照 ``xuanpu up`` 的生产路径起应用（``cli.commands._up_run.serve`` 的各步）：

1. ``ensure_initialized`` 在临时数据目录里生成单人自托管的 ``config.yaml`` 与根凭据（SQLite 控制面与
   核心存储同一个库、第一版开着、注册关着只认设置令牌）；
2. 组合全部真组合模块（``compose_all`` 的各步，按文件名顺序），先拿单实例锁再迁移（同 ``serve``），
   锁交给平台、打开平台、``create_app``，进入应用生命周期（资源打开、补接线、就绪回调、工作者）；
3. ``restart()`` 退出生命周期、关掉平台（锁随平台释放），再在**同一个数据目录**上重拿锁、重来一遍。

主人用设置链接里的令牌经 ``POST /v2/auth/signup`` 注册、经 ``PUT /v2/models/key`` 填模型密钥；连 Google
前照连接手册的自托管做法配应用（``configure_google_app``：配置里写 client id 与 secret 名、
``app_secrets_tenant`` 写成主人的 owner_id，secret 放进主人的租户，重启生效），再走 v2 连接流程。

只换两样（端到端的规矩）：

- **模型**在供应商出口换：``overrides={ProviderEgress: ScriptedEgress}``，L10 的真网关（取主人存的
  密钥、准入、预算、闸门、计量、记账）照常跑，见 ``_model``；
- **时钟**经组合根的 ``WallClock`` 端口换成 ``ShiftedClock``（墙上时间加一个可调的偏移）：定时器、
  处理器、用量的自然月都看这只钟，``advance_to`` 把它拨到某个时刻（晨报等到点的事）；
- **对方平台**在 HTTP 层换：连接线的 ``connections.compose(composer, transport=...)`` 拿到
  ``httpx.MockTransport``，后面是有状态的假 Google（``tests/plugins/connections/fake_google.py``），
  仍包在连接线的出口白名单里。这是 ``compose_all`` 与生产唯一的不同：生产调
  ``connections.compose(composer)``，传输缺省是真网。

不绑端口：``httpx.AsyncClient(transport=httpx.ASGITransport(app))``，cookie 留在客户端里。
"""

from __future__ import annotations

import asyncio
import importlib
import time
from contextlib import AsyncExitStack
from datetime import timedelta
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx
import pytest
import yaml

from cli.commands import _up_run
from cli.commands._up_init import CONFIG_FILE, DB_FILE, ensure_initialized
from plugins.connections.google.client import GOOGLE_HOSTS
from scripts.acceptance import selfhost_up
from server.api import create_app
from server.bootstrap import instance_guard, open_platform
from server.composition import Composer, connections, import_event_modules, lane_modules
from server.kernel.clock import WallClock
from server.kernel.config import load_config
from server.kernel.events.clock import utc_now
from server.kernel.models.providers import ProviderEgress
from server.kernel.owner.ports import OwnerBootstrap
from server.kernel.scope import OwnerId, ScopeIssuer
from server.kernel.storage.ports import Storage
from tests.e2e.v1._model import ScriptedEgress, ScriptedProvider
from tests.plugins.connections.fake_google import FakeGoogle

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from datetime import datetime
    from pathlib import Path

    from server.kernel.config import ServerConfig
    from server.kernel.runtime.instance_guard import InstanceGuard
    from server.platform import Platform

BASE_URL = "http://127.0.0.1:8420"
"""应用的对外地址（``ensure_initialized`` 缺省写的那个）。"""
OWNER_EMAIL = "owner@x.com"
"""场景里的主人；假 Google 发的令牌都认这个邮箱。"""
PASSWORD = "e2e-pass-word-123"
"""主人的口令。"""
TIMEZONE = "Asia/Shanghai"
"""主人的时区。"""
GOOGLE_SECRET_REF = "google-app"
"""Google 应用 secret 在保管库里的名字。"""
GOOGLE_SECRET = "google-app-secret-value"
"""Google 应用 secret（假 Google 不验它）。"""
MODEL_KEY = "sk-e2e-0000000000000000"
"""主人填的模型密钥（脚本化的供应商不验它）。"""
WRITE = selfhost_up.WRITE_HEADERS
"""写请求带的防跨站头。"""


def _configure_google(data_dir: Path, owner_id: str) -> None:
    """照连接手册的自托管做法配 Google 应用：配置里写 client id 与 secret 的名字，secret 放在
    主人自己的租户下（``app_secrets_tenant`` 写成主人的 owner_id）。"""
    path = data_dir / CONFIG_FILE
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["v1"]["connections"] = {
        "app_secrets_tenant": owner_id,
        "google": {"client_id": "g-client", "client_secret_ref": GOOGLE_SECRET_REF}}
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")


def compose_production(config: ServerConfig, *, transport: httpx.AsyncBaseTransport,
                       overrides: dict[type[Any], object]) -> Composer:
    """``compose_all`` 的各步，只多给连接线一个对方平台的假传输（见模块文档）。"""
    composer = Composer(config.v1, server=config, overrides=overrides)
    import_event_modules()
    for path in lane_modules():
        module = importlib.import_module(path)
        if module is connections:
            connections.compose(composer, transport=transport)
        else:
            module.compose(composer)
    composer.finish()
    return composer


def _routed(google: FakeGoogle) -> httpx.MockTransport:
    """Google 的主机交给假 Google；别的主机回 599（白名单本来也放不过去）。"""

    def handle(request: httpx.Request) -> httpx.Response:
        """按主机分发。"""
        if request.url.host in GOOGLE_HOSTS:
            return google.handler(request)
        return httpx.Response(599)

    return httpx.MockTransport(handle)


class ShiftedClock:
    """可拨的钟：墙上时间加偏移（实现 ``WallClock``）；拨过之后照样往前走。"""

    def __init__(self) -> None:
        """不偏移。"""
        self._offset = timedelta(0)

    def __call__(self) -> datetime:
        """带时区的「现在」。"""
        return utc_now() + self._offset

    def advance_to(self, at: datetime) -> None:
        """把钟拨到 ``at``（只许往后拨）。"""
        now = self()
        if at < now:
            raise AssertionError(f"钟只许往后拨：{at} 早于 {now}")
        self._offset += at - now


class V1World:
    """一个跑在临时数据目录上的第一版应用（见模块文档）。"""

    def __init__(self, data_dir: Path) -> None:
        """数据目录；模型与假 Google 跨重启保留（对方平台的状态不随我们重启）。"""
        self.data_dir = data_dir
        self.model = ScriptedProvider()
        self.egress = ScriptedEgress(self.model)
        self.clock = ShiftedClock()
        self.google = FakeGoogle(tokens={})
        self.google.token_owner = OWNER_EMAIL
        self._runner: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()
        self.composer: Composer
        self.http: httpx.AsyncClient
        self._cookies = httpx.Cookies()
        self._google_app = False
        self.platform: Platform
        self._app: Any = None
        self.ack_window: float | None = None
        """不为 None 时（重）起应用用它盖掉 ``v1.steward.ack_window_seconds``（缩短回执窗口，
        让「模型比窗口慢」的场景不必真等 3 秒以上）。"""

    # ---- 起停 ----

    async def start(self) -> None:
        """按 ``xuanpu up`` 的路径起应用；生命周期在一个专门的任务里进出（见 ``_serve``）。"""
        ensure_initialized(self.data_dir, host="127.0.0.1", port=8420, public_url=None)
        config = load_config(self.data_dir / CONFIG_FILE, variables={})
        if self.ack_window is not None:
            steward = config.v1.steward.model_copy(
                update={"ack_window_seconds": self.ack_window})
            config = config.model_copy(
                update={"v1": config.v1.model_copy(update={"steward": steward})})
        self.composer = compose_production(config, transport=_routed(self.google),
                                           overrides={ProviderEgress: self.egress,
                                                      WallClock: self.clock})
        # 同 ``serve``：先拿单实例锁再迁移，锁交给平台，平台关闭时释放
        guard = instance_guard(config)
        await guard.acquire()
        try:
            await _up_run._migrate(config, self.composer, lambda _: None)
        except BaseException:
            await guard.close()
            raise
        ready, self._stopping = asyncio.Event(), asyncio.Event()
        self._runner = asyncio.create_task(self._serve(config, guard, ready))
        # 起不来时任务先结束：把它的异常抛给调用方，锁放掉（关闭是幂等的）
        waiter = asyncio.create_task(ready.wait())
        await asyncio.wait({waiter, self._runner}, return_when=asyncio.FIRST_COMPLETED)
        if not ready.is_set():
            waiter.cancel()
            try:
                await self._runner
            finally:
                await guard.close()
            raise AssertionError("应用没起来")

    async def _serve(self, config: ServerConfig, guard: InstanceGuard,
                     ready: asyncio.Event) -> None:
        """打开平台、进入应用生命周期、开 HTTP 客户端，等到 ``stop``；进出都在同一个任务里
        （anyio 的取消域不许跨任务退出，而夹具与用例跑在不同任务里）。"""
        async with AsyncExitStack() as stack:
            self.platform = await stack.enter_async_context(open_platform(config, guard=guard))
            app = create_app(self.platform, composer=self.composer)
            self._app = app
            await stack.enter_async_context(app.router.lifespan_context(app))
            self.http = await stack.enter_async_context(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=BASE_URL,
                cookies=self._cookies, headers=WRITE, timeout=30))
            ready.set()
            await self._stopping.wait()
            self._cookies = httpx.Cookies(self.http.cookies)

    async def stop(self) -> None:
        """退出生命周期、关掉平台；cookie 留着（同一个浏览器）。"""
        if self._runner is None:
            return
        runner, self._runner = self._runner, None
        self._stopping.set()
        await runner

    async def restart(self) -> None:
        """关掉应用，在同一个数据目录上再起一次。"""
        await self.stop()
        await self.start()

    # ---- 主人 ----

    async def signup(self, email: str = OWNER_EMAIL) -> dict[str, Any]:
        """用设置链接里的令牌注册首位主人（登录态留在客户端），再填上模型密钥。"""
        link = await self.composer.port(OwnerBootstrap).setup_link()
        assert link is not None, "没有设置链接：数据目录里已经有主人了"
        token = selfhost_up.parse_setup_token(f"{selfhost_up.LINK_PREFIX}{link}")
        signed = await self.http.post("/v2/auth/signup", json={
            "email": email, "password": PASSWORD, "timezone": TIMEZONE, "setup_token": token})
        assert signed.status_code == 201, signed.text
        key = await self.http.put("/v2/models/key",
                                  json={"provider": "openai", "api_key": MODEL_KEY})
        assert key.status_code == 200, key.text
        me = await self.http.get("/v2/me")
        assert me.status_code == 200, me.text
        return dict(me.json())

    def client(self) -> httpx.AsyncClient:
        """另开一个连同一应用的客户端（另一个浏览器，cookie 各自的）；调用方负责关掉。"""
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self._app), base_url=BASE_URL,
                                 headers=WRITE, timeout=30)

    async def invite(self, http: httpx.AsyncClient, email: str) -> dict[str, Any]:
        """用邀请链接在 ``http`` 这个客户端上注册另一位主人（同一台服务器上的第二个玄圃）。"""
        bootstrap: Any = self.composer.port(OwnerBootstrap)
        link = await bootstrap.invite_link(email)
        token = parse_qs(urlsplit(link).fragment)["token"][0]
        signed = await http.post("/v2/auth/signup", json={
            "email": email, "password": PASSWORD, "timezone": TIMEZONE, "setup_token": token})
        assert signed.status_code == 201, signed.text
        me = await http.get("/v2/me")
        assert me.status_code == 200, me.text
        return dict(me.json())

    async def configure_google_app(self) -> None:
        """运营者配 Google 应用（见 ``_configure_google``），重启让配置生效。"""
        owner_id = str((await self.get("/v2/me"))["owner_id"])
        _configure_google(self.data_dir, owner_id)
        await self.platform.vault.put(owner_id, GOOGLE_SECRET_REF, GOOGLE_SECRET,
                                      actor="operator")
        await self.restart()

    async def connect_google(self, capabilities: list[str] | None = None) -> str:
        """经 v2 连接流程连上 Google（换令牌在 HTTP 层由假 Google 答），返回连接 id。

        还没配 Google 应用就先配（``configure_google_app``）。
        """
        if not self._google_app:
            await self.configure_google_app()
            self._google_app = True
        body = None if capabilities is None else {"capabilities": capabilities}
        started = await self.http.post("/v2/connections/google/start", json=body)
        assert started.status_code == 200 and started.json()["ok"], started.text
        url = started.json()["data"]["authorize_url"]
        state = parse_qs(urlsplit(url).query)["state"][0]
        back = await self.http.get("/v2/connections/google/callback",
                                   params={"code": "code-google-e2e-zq8", "state": state})
        assert back.status_code == 303, back.text
        query = parse_qs(urlsplit(back.headers["location"]).query)
        assert query["status"] == ["connected"], query
        return query["connection"][0]

    # ---- 对话与观察 ----

    async def say(self, text: str, request_id: str | None = None) -> dict[str, Any]:
        """主人说一句（multipart，同网页）；交回接口的响应体。"""
        rid = request_id or f"e2e-{time.monotonic_ns()}"
        resp = await self.http.post("/v2/conversation/messages",
                                    files={"request_id": (None, rid), "text": (None, text)})
        assert resp.status_code == 200, resp.text
        return dict(resp.json())

    async def messages(self) -> list[dict[str, Any]]:
        """最近一页对话（正序）。"""
        resp = await self.http.get("/v2/conversation/messages", params={"limit": 50})
        assert resp.status_code == 200, resp.text
        return list(resp.json()["items"])

    async def reply_after(self, message_id: str, timeout: float = 10.0) -> dict[str, Any]:
        """等 ``message_id``（主人的话或「在办」回执）之后的第一条管家消息，交回它。"""

        async def next_reply() -> dict[str, Any] | None:
            """对话里排在那条之后的第一条管家消息。"""
            items = await self.messages()
            ids = [m["id"] for m in items]
            if message_id not in ids:
                return None
            later = items[ids.index(message_id) + 1:]
            return next((m for m in later if m["role"] == "butler"), None)

        found: dict[str, Any] = await wait_for(next_reply, timeout)
        return found

    async def final_reply(self, out: dict[str, Any]) -> dict[str, Any]:
        """``say`` 的响应对应的那条真回复：办完了就是它，「在办」就等回执之后那条。"""
        if out["state"] == "done":
            return dict(out["reply"])
        return await self.reply_after(out["reply"]["id"])

    async def command(self, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        """在「更多」里执行一条命令（手动兜底）。"""
        resp = await self.http.post(f"/v2/commands/{name}", json=payload)
        assert resp.status_code == 200 and resp.json()["ok"], resp.text
        return dict(resp.json())

    async def query(self, name: str, **params: Any) -> Any:
        """执行一条查询，交回 ``data``。"""
        resp = await self.http.get(f"/v2/queries/{name}", params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()["data"]

    async def stored(self, collection: str, doc_id: str) -> dict[str, Any] | None:
        """主人名下存着的一份文档正文（看处理器记下的结果，如晨报跳过）；没有为 None。"""
        owner = OwnerId(str((await self.get("/v2/me"))["owner_id"]))
        issuer = cast("ScopeIssuer", self.composer.port(ScopeIssuer))
        storage = cast("Storage", self.composer.port(Storage))
        scope = await issuer.system(owner, actor_id="e2e")
        doc = await storage.documents.get(scope, collection, doc_id)
        return None if doc is None else dict(doc.body)

    def sqlite_path(self) -> Path:
        """数据目录里的 SQLite 库（控制面与核心存储同一个）。"""
        return self.data_dir / DB_FILE

    async def get(self, path: str, **params: Any) -> Any:
        """GET 一条 v2 接口，交回 JSON。"""
        resp = await self.http.get(path, params=params)
        assert resp.status_code == 200, resp.text
        return resp.json()


async def wait_for(probe: Callable[[], Any], timeout: float, interval: float = 0.05) -> Any:
    """轮询 ``probe``（异步函数）直到交回真值；超时报错。"""
    deadline = time.monotonic() + timeout
    while True:
        found = await probe()
        if found:
            return found
        if time.monotonic() > deadline:
            raise AssertionError(f"{timeout} 秒内没等到")
        await anyio.sleep(interval)


@pytest.fixture
async def v1_world(tmp_path: Path) -> AsyncIterator[V1World]:
    """起好的第一版应用（还没有主人）；用完关掉。"""
    w = V1World(tmp_path / "data")
    await w.start()
    try:
        yield w
    finally:
        await w.stop()
