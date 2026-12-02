"""ASGI 流式驱动：直接以 ASGI 调用应用，逐帧读 SSE（``httpx.ASGITransport`` 会等整个响应体，不能用）。

不叫 ``test_*.py``：它是测试用的辅助模块，不是测试。
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import MutableMapping


class StreamHandle:
    """一条开着的流：读帧、看状态、关闭。"""

    def __init__(self, task: asyncio.Task[None], disconnect: asyncio.Event,
                 chunks: asyncio.Queue[bytes | None], started: asyncio.Future[dict[str, Any]]) -> None:
        """记录应用任务、断开信号、body 块队列与响应开始信息。"""
        self._task = task
        self._disconnect = disconnect
        self._chunks = chunks
        self._started = started
        self._buffer = b""
        self.status = 0
        self.headers: dict[str, str] = {}

    async def wait_started(self, timeout: float = 1.0) -> None:
        """等响应开始，记下状态码与响应头。"""
        start = await asyncio.wait_for(asyncio.shield(self._started), timeout)
        self.status = start["status"]
        self.headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}

    async def next_frame(self, timeout: float = 1.0) -> dict[str, str] | None:
        """下一个有数据的帧（解析 id/event/data，跳过注释帧）；超时或流结束返回 None。"""
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            while b"\n\n" in self._buffer:
                raw, self._buffer = self._buffer.split(b"\n\n", 1)
                parsed: dict[str, str] = {}
                for line in raw.decode().split("\n"):
                    if line.startswith(":") or ": " not in line:
                        continue
                    key, value = line.split(": ", 1)
                    parsed[key] = value
                if parsed:
                    return parsed
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            try:
                chunk = await asyncio.wait_for(self._chunks.get(), remaining)
            except TimeoutError:
                return None
            if chunk is None:
                return None
            self._buffer += chunk

    async def close(self) -> None:
        """置位断开并等应用任务结束（最多 2 秒，超时取消）。"""
        self._disconnect.set()
        try:
            await asyncio.wait_for(asyncio.shield(self._task), 2)
        except TimeoutError:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task


async def open_stream(app: Any, path: str, headers: dict[str, str] | None = None) -> StreamHandle:
    """以 GET 打开一条流，返回句柄（响应头已到）。``path`` 可带查询串。"""
    route, _, query = path.partition("?")
    scope: MutableMapping[str, Any] = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "http", "path": route, "raw_path": route.encode(), "query_string": query.encode(),
        "headers": [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()],
        "server": ("xuanpu", 80), "client": ("127.0.0.1", 1), "root_path": "",
    }
    disconnect = asyncio.Event()
    chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
    started: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    sent_request = False

    async def receive() -> dict[str, Any]:
        """先给空请求体，再等断开信号。"""
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        """响应开始与 body 块。"""
        if message["type"] == "http.response.start":
            if not started.done():
                started.set_result(dict(message))
        elif message["type"] == "http.response.body":
            if message.get("body"):
                chunks.put_nowait(bytes(message["body"]))
            if not message.get("more_body"):
                chunks.put_nowait(None)

    async def run() -> None:
        """跑应用；结束时放行等待者。"""
        try:
            await app(scope, receive, send)
        finally:
            chunks.put_nowait(None)
            if not started.done():
                started.set_exception(RuntimeError("应用没有开始响应"))

    handle = StreamHandle(asyncio.create_task(run()), disconnect, chunks, started)
    await handle.wait_started()
    return handle
