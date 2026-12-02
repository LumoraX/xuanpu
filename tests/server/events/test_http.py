"""``/v2/stream``、``/v2/overview``、``/v2/stage`` 的接口测试。"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

from server.api import create_app
from server.api.v2.stream import event_frames
from server.composition import compose_all
from server.contexts.steward.commission.api import CommissionApi
from server.kernel.config import ServerConfig
from server.kernel.events.ports import EventSubscriber, PresenceTracker
from server.kernel.scope import Actor
from tests.fakes.scope import scope_for
from tests.server.events.asgi_stream import StreamHandle, open_stream

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.composition import Composer

KEY = base64.b64encode(b"k" * 32).decode()
A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}
MODULES = ["tests.server.events.l3_fakes", "server.composition.events"]
BUTLER = Actor("butler", "butler")


def _config(*, enabled: bool = True, events: dict[str, Any] | None = None) -> ServerConfig:
    """第一版与测试认证的配置；``events`` 是 ``v1.events`` 段的覆盖。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "v1": {"enabled": enabled, "test_auth": True, "events": events or {}},
        **({} if enabled else {"models": {"base_url": "http://gw/v1", "api_key": "k",
                                          "tiers": {t: {"model": t} for t in ("fast", "balanced", "deep")}}})})


@pytest.fixture
def env(world: Any) -> Any:
    """返回异步上下文工厂：在测试自己的任务里打开资源（fixture 与测试不同任务，不能跨任务退出）。"""

    @contextlib.asynccontextmanager
    async def opened(events: dict[str, Any] | None = None
                     ) -> AsyncIterator[tuple[Any, Composer]]:
        """打开资源的应用与组合根；``events`` 覆盖 ``v1.events`` 段。"""
        composer = compose_all(_config(events=events), modules=MODULES)
        app = create_app(world.platform, composer=composer)
        async with composer.run():
            yield app, composer

    return opened


def _streams(presence: PresenceTracker, owner: str) -> int:
    """某位主人现在打开着的流数（看真实现的记录）。"""
    return presence._owners[owner].streams  # type: ignore[attr-defined]  # noqa: SLF001


async def _open_many(composer: Composer, owner: str, count: int, *, start: int = 0) -> None:
    """给某位主人开 count 件委托，各产生一条事件。"""
    api = cast("CommissionApi", composer.port(CommissionApi))
    scope = scope_for(owner).as_actor(BUTLER)
    for i in range(start, start + count):
        await api.open(scope, f"事{i}", source_message_id=f"m{i}")


async def _ids(handle: StreamHandle, count: int) -> list[int]:
    """读 count 帧的 id。"""
    out: list[int] = []
    for _ in range(count):
        got = await handle.next_frame(2.0)
        assert got is not None
        out.append(int(got["id"]))
    return out


async def test_stream_replay_reconnect_live(env: Any) -> None:
    """补读、断线重连不重不缺、再收实时事件；data 里键齐全。"""
    async with env() as (app, composer):
        await _open_many(composer, "own_a", 20)
        first = await open_stream(app, "/v2/stream?after_seq=10", A)
        try:
            assert first.status == 200
            assert first.headers["cache-control"] == "no-cache"
            assert first.headers["x-accel-buffering"] == "no"
            assert await _ids(first, 5) == [11, 12, 13, 14, 15]
        finally:
            await first.close()
        second = await open_stream(app, "/v2/stream", {**A, "Last-Event-ID": "15"})
        try:
            assert await _ids(second, 5) == [16, 17, 18, 19, 20]
            await _open_many(composer, "own_a", 1, start=20)
            live = await second.next_frame(1.0)
            assert live is not None and live["id"] == "21"
            assert live["event"] == "steward.CommissionOpened"
            data = json.loads(live["data"])
            assert {"event_id", "seq", "type", "actor", "at", "commission_id", "causation_id",
                    "payload", "trust", "stage"} <= set(data)
            assert data["seq"] == 21 and data["stage"] is not None
        finally:
            await second.close()


async def test_stream_isolation(env: Any) -> None:
    """B 的流收不到 A 的事件；overview 与 stage 也读不到。"""
    async with env() as (app, composer):
        await _open_many(composer, "own_a", 6)
        for query, extra in (("after_seq=0", {}), ("", {"Last-Event-ID": "0"}), ("after_seq=5", {})):
            handle = await open_stream(app, f"/v2/stream?{query}", {**B, **extra})
            try:
                assert await handle.next_frame(0.3) is None
            finally:
                await handle.close()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
            overview = await http.get("/v2/overview", headers=B)
            assert overview.status_code == 200 and overview.json()["in_progress"] == []
            stage = await http.get("/v2/stage", headers=B)
            assert stage.json() == {"events": [], "last_seq": 0}


async def test_stage_without_cursor_gives_latest_recent(env: Any) -> None:
    """不带 after_seq：只给最近 ``stage_recent`` 条，``last_seq`` 是日志头；带了才给其后全部。"""
    async with env({"stage_recent": 3}) as (app, composer):
        await _open_many(composer, "own_a", 5)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
            latest = (await http.get("/v2/stage", headers=A)).json()
            full = (await http.get("/v2/stage?after_seq=0", headers=A)).json()
        assert len(full["events"]) == 5 and full["last_seq"] == 5
        assert latest["events"] == full["events"][-3:]
        assert latest["last_seq"] == 5


@pytest.mark.parametrize(("query", "headers"), [
    ("after_seq=-1", {}), ("after_seq=abc", {}), ("after_seq=9223372036854775808", {}),
    ("", {"Last-Event-ID": "x"}), ("", {"Last-Event-ID": "-3"}),
])
async def test_bad_cursor_is_400(env: Any, query: str,
                                 headers: dict[str, str]) -> None:
    """游标不合法一律 400（不是 FastAPI 的 422）。"""
    async with env() as (app, _):
        handle = await open_stream(app, f"/v2/stream?{query}", {**A, **headers})
        try:
            assert handle.status == 400
        finally:
            await handle.close()


async def test_presence_online_while_streaming(env: Any) -> None:
    """流开着在线，关了之后断开登记（最后一条流关掉）。"""
    async with env() as (app, composer):
        presence = cast("PresenceTracker", composer.port(PresenceTracker))
        handle = await open_stream(app, "/v2/stream", A)
        try:
            await asyncio.sleep(0.05)
            assert await presence.online(scope_for("own_a"))
            assert _streams(presence, "own_a") == 1
        finally:
            await handle.close()
        assert _streams(presence, "own_a") == 0


async def test_overview_and_stage_http(env: Any) -> None:
    """开一件委托后概览「在办」与舞台都有它；无登录 401。"""
    async with env() as (app, composer):
        api = cast("CommissionApi", composer.port(CommissionApi))
        opened = await api.open(scope_for("own_a").as_actor(BUTLER), "订机票", source_message_id="m1")
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
            overview = await http.get("/v2/overview", headers=A)
            assert [i["ref"] for i in overview.json()["in_progress"]] == [opened.id]
            stage = (await http.get("/v2/stage?after_seq=0", headers=A)).json()
            events = await _event_types(composer, stage["events"])
            assert "steward.CommissionOpened" in events and stage["last_seq"] >= 1
            assert (await http.get("/v2/overview")).status_code == 401
            assert (await http.get("/v2/stage")).status_code == 401
            assert (await http.get("/v2/stage?after_seq=-1", headers=A)).status_code == 400


async def _event_types(composer: Composer, stage_events: list[dict[str, Any]]) -> set[str]:
    """舞台事件的 event_ref 对应的事件类型（读主人 A 全部事件，取到为止）。"""
    sub = cast("EventSubscriber", composer.port(EventSubscriber))
    refs = {e["event_ref"] for e in stage_events}
    out: set[str] = set()
    async with asyncio.timeout(2):
        async for env in sub.subscribe(scope_for("own_a"), after_seq=0):
            if env.event_id in refs:
                out.add(env.type)
            if len(out) == len(refs):
                break
    return out


async def test_disabled_is_404(world: Any) -> None:
    """开关关着：/v2/stream 与 /v2/overview 都是 404。"""
    composer = compose_all(_config(enabled=False), modules=MODULES)
    app = create_app(world.platform, composer=composer)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        for path in ("/v2/stream", "/v2/overview", "/v2/stage"):
            assert (await http.get(path, headers=A)).status_code == 404


class _Req:
    """给 event_frames 用的假请求：认证函数由测试替换。"""

    def __init__(self, owners: list[str | None]) -> None:
        """每次重认证依次返回的主人（None 表示认证失败）。"""
        self.owners = owners
        self.app = type("A", (), {"state": type("S", (), {})()})()
        self.headers: dict[str, str] = {}

    async def is_disconnected(self) -> bool:
        """从不断开。"""
        return False


async def test_reauth_ends_stream_on_other_owner_or_failure(
        env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """保活轮重认证：失败或换了主人就结束，并且断开登记。"""
    async with env() as (_, composer):
        from server.api.v2 import stream as stream_mod
        from server.kernel.errors import AuthenticationError
        sub = cast("EventSubscriber", composer.port(EventSubscriber))
        presence = cast("PresenceTracker", composer.port(PresenceTracker))
        for outcome in ("fail", "other"):
            async def fake_require(_request: Any, outcome: str = outcome) -> Any:
                """第一轮重认证就失败或换主人。"""
                if outcome == "fail":
                    raise AuthenticationError("过期")
                return scope_for("own_b")

            monkeypatch.setattr(stream_mod, "require_scope", fake_require)
            frames = event_frames(cast("Any", _Req([])), scope_for("own_a"), subscriber=sub,
                                  presence=presence, after_seq=0, locale="zh", keepalive=0.05)
            got: list[bytes] = []
            async with asyncio.timeout(2):
                async for chunk in frames:
                    got.append(chunk)
            assert got == [b": keepalive\n\n"]
            assert _streams(presence, "own_a") == 0


async def test_generator_cancel_disconnects_presence(env: Any) -> None:
    """生成器被关闭（客户端断开）时 disconnect 在 finally 里照常执行。"""
    async with env() as (_, composer):
        sub = cast("EventSubscriber", composer.port(EventSubscriber))
        presence = cast("PresenceTracker", composer.port(PresenceTracker))
        frames = event_frames(cast("Any", _Req([])), scope_for("own_a"), subscriber=sub,
                              presence=presence, after_seq=0, locale="zh", keepalive=0.05)
        first = await asyncio.wait_for(anext(frames), 1)
        assert first == b": keepalive\n\n"
        assert _streams(presence, "own_a") == 1
        await frames.aclose()
        assert _streams(presence, "own_a") == 0


async def test_busy_stream_reauths_between_events(
        env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """事件不断地来（从不空闲）：登录被撤销后流照样在下一次重认证时结束，不再推事件。"""
    async with env() as (_, composer):
        from server.api.v2 import stream as stream_mod
        from server.kernel.errors import AuthenticationError
        sub = cast("EventSubscriber", composer.port(EventSubscriber))
        presence = cast("PresenceTracker", composer.port(PresenceTracker))
        revoked = asyncio.Event()

        async def fake_require(_request: Any) -> Any:
            """撤销之前认得出主人 A，之后认证失败。"""
            if revoked.is_set():
                raise AuthenticationError("已撤销")
            return scope_for("own_a")

        async def produce() -> None:
            """每 10 毫秒提交一条，比保活间隔密得多。"""
            for i in range(1000):
                await _open_many(composer, "own_a", 1, start=i)
                await asyncio.sleep(0.01)

        monkeypatch.setattr(stream_mod, "require_scope", fake_require)
        producer = asyncio.create_task(produce())
        frames = event_frames(cast("Any", _Req([])), scope_for("own_a"), subscriber=sub,
                              presence=presence, after_seq=0, locale="zh", keepalive=0.05)
        got: list[bytes] = []
        try:
            async with asyncio.timeout(3):
                async for chunk in frames:
                    got.append(chunk)
                    if len(got) == 5:
                        revoked.set()
                        revoked_at = len(got)
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
        # 撤销后最多再推出一个重认证间隔里已经在路上的那一帧
        assert len(got) <= revoked_at + 1
        assert _streams(presence, "own_a") == 0


async def test_presence_uses_injected_clock(env: Any) -> None:
    """在线登记的时间来自注入的时钟，不是墙上时钟。"""
    from datetime import UTC, datetime
    fixed = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
    async with env() as (_, composer):
        sub = cast("EventSubscriber", composer.port(EventSubscriber))
        presence = cast("PresenceTracker", composer.port(PresenceTracker))
        frames = event_frames(cast("Any", _Req([])), scope_for("own_a"), subscriber=sub,
                              presence=presence, after_seq=0, locale="zh", keepalive=0.05,
                              now=lambda: fixed)
        await asyncio.wait_for(anext(frames), 1)
        assert await presence.last_seen(scope_for("own_a")) == fixed
        await frames.aclose()
        assert await presence.last_seen(scope_for("own_a")) == fixed
