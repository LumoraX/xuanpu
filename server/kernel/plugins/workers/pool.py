"""按 ``(owner_id, plugin_id, version)`` 隔离的进程外沙盒 worker 池（M2）。

- 懒启动：首次调用时才按 ``(owner_id, plugin_id, version)`` 开沙盒启动子进程；
- 最小环境：子进程仅拿 ``handle.process_env()`` 加显式只读 ``PYTHONPATH``，绝不继承宿主环境变量；
- 协议：行分隔 JSON-RPC 2.0 over stdio；
- 空闲回收：超过 ``idle_seconds`` 自动停进程组并清理沙盒工作区；
- 崩溃/超时隔离：任一 worker 超时或异常退出只影响该次调用，立即强杀其进程组并从池中摘除，
  绝不影响内核主事件循环或其他主人的 worker。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import taifeng
from ulid import ULID

from server.kernel.errors import PlatformError
from server.kernel.runtime.sandbox import LocalSandboxProvider, SandboxHandle, kill_process_group

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.scope import OwnerId

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[4]


def runtime_readable_roots() -> tuple[Path, ...]:
    """Python 运行时与仓库插件代码可读目录（供本机沙盒 worker 加载解释器与一方插件）。"""
    candidates = [
        Path(sys.executable).resolve().parent.parent,
        Path(sys.prefix).resolve(),
        Path(sys.base_prefix).resolve(),
        _REPO_ROOT / "plugins",
        _REPO_ROOT / "spec",
        _REPO_ROOT / "server",
        _REPO_ROOT / "external",
    ]
    seen: list[Path] = []
    for path in candidates:
        if path.exists() and path not in seen:
            seen.append(path)
    return tuple(seen)


class WorkerCallError(PlatformError):
    """进程外 worker 不可用、超时或中途崩溃。"""

    code = "plugin_worker_error"
    status = 502

    def __init__(self, message: str, *, retryable: bool = False, uncertain: bool = False) -> None:
        """记下是否可重试以及副作用结果是否不明（供过闸层判定 ``unknown``）。"""
        super().__init__(message)
        self.retryable = retryable
        self.uncertain = uncertain


class WorkerRpcError(PlatformError):
    """worker 进程正常返回了结构化 JSON-RPC 业务错误。"""

    code = "plugin_worker_rpc_error"
    status = 502

    def __init__(
        self,
        rpc_code: str,
        message: str,
        *,
        data: dict[str, Any] | None = None,
    ) -> None:
        """保留远端结构化错误码与详情。"""
        super().__init__(message)
        self.rpc_code = rpc_code
        self.data = data or {}


@dataclass(frozen=True)
class WorkerLaunchSpec:
    """启动一个进程外插件 worker 的描述。"""

    plugin_id: str
    version: str
    argv: tuple[str, ...]
    network: bool = False
    readable_roots: tuple[Path, ...] = ()
    unreadable_roots: tuple[Path, ...] = ()
    extra_env: tuple[tuple[str, str], ...] = ()


@dataclass
class _RunningWorker:
    """运行中的一个沙盒 worker 句柄。"""

    key: tuple[str, str, str]
    handle: SandboxHandle
    process: taifeng.CommandProcess
    workdir: Path
    lock: asyncio.Lock
    last_used: float
    spec: WorkerLaunchSpec

    def alive(self) -> bool:
        """子进程是否仍在运行。"""
        return self.process.returncode is None


class ScopedWorkerPool:
    """按 ``(owner_id, plugin_id, version)`` 隔离的沙盒 worker 进程池。"""

    def __init__(
        self,
        *,
        idle_seconds: float = 300.0,
        call_timeout_seconds: float = 30.0,
        workspace_root: Path | None = None,
        unreadable_roots: tuple[Path, ...] = (),
        clock: Callable[[], float] = time.monotonic,
        sandboxes: LocalSandboxProvider | None = None,
    ) -> None:
        """配置空闲回收时限、单次调用时限、工作区根目录与额外禁止读取目录。"""
        self._idle_seconds = idle_seconds
        self._call_timeout = call_timeout_seconds
        self._workspace_root = workspace_root
        self._unreadable_roots = unreadable_roots
        self._clock = clock
        self._sandboxes = sandboxes or LocalSandboxProvider()
        self._workers: dict[tuple[str, str, str], _RunningWorker] = {}
        self._pool_lock = asyncio.Lock()

    def active_keys(self) -> tuple[tuple[str, str, str], ...]:
        """当前池中活跃 worker 的键集合 ``(owner_id, plugin_id, version)``。"""
        return tuple(self._workers)

    def worker_pid(self, owner_id: OwnerId, plugin_id: str, version: str) -> int | None:
        """查询某个活跃 worker 的操作系统 PID（测试与运维排查用）。"""
        running = self._workers.get((str(owner_id), plugin_id, version))
        if running is None or not running.alive():
            return None
        pid = getattr(running.process, "pid", None)
        return pid if isinstance(pid, int) else None

    async def call(
        self,
        owner_id: OwnerId,
        spec: WorkerLaunchSpec,
        method: str,
        params: dict[str, Any],
        *,
        timeout_seconds: float | None = None,
        uncertain_on_crash: bool = False,
    ) -> dict[str, Any]:
        """调用指定主人的插件 worker；首次调用时懒启动，超时或崩溃立即清理进程组。"""
        worker = await self._get_or_start(owner_id, spec)
        timeout = self._call_timeout if timeout_seconds is None else timeout_seconds
        req_id = f"rpc_{ULID()}"
        line = json.dumps(
            {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params},
            ensure_ascii=False,
        ).encode("utf-8") + b"\n"

        async with worker.lock:
            if not worker.alive():
                await self._drop(worker.key)
                raise WorkerCallError(
                    f"插件 worker {spec.plugin_id} 已退出",
                    retryable=not uncertain_on_crash,
                    uncertain=uncertain_on_crash,
                )
            try:
                response = await asyncio.wait_for(
                    self._exchange(worker.process, line, req_id), timeout=timeout
                )
            except TimeoutError as exc:
                await self._drop(worker.key)
                raise WorkerCallError(
                    f"插件 worker {spec.plugin_id} 调用超时（>{timeout}s）",
                    retryable=not uncertain_on_crash,
                    uncertain=uncertain_on_crash,
                ) from exc
            except WorkerRpcError:
                worker.last_used = self._clock()
                raise
            except Exception as exc:
                await self._drop(worker.key)
                raise WorkerCallError(
                    f"插件 worker {spec.plugin_id} 异常退出：{type(exc).__name__}",
                    retryable=not uncertain_on_crash,
                    uncertain=uncertain_on_crash,
                ) from exc
            worker.last_used = self._clock()
            return response

    async def _exchange(
        self, process: taifeng.CommandProcess, line: bytes, expected_id: str
    ) -> dict[str, Any]:
        """向 worker stdin 写一行 JSON-RPC 请求并读取匹配 ``id`` 的响应行。"""
        stdin = getattr(process, "stdin", None)
        stdout = getattr(process, "stdout", None)
        if stdin is None or stdout is None:
            raise OSError("worker 缺少 stdio 管道")
        stdin.write(line)
        await stdin.drain()
        while True:
            raw = await stdout.readline()
            if not raw:
                stderr = getattr(process, "stderr", None)
                detail = ""
                if stderr is not None:
                    with contextlib.suppress(Exception):
                        tail = await asyncio.wait_for(stderr.read(4096), timeout=0.5)
                        detail = tail.decode("utf-8", errors="replace").strip()[-300:]
                if detail:
                    logger.warning("worker stderr: %s", detail)
                raise EOFError(f"worker stdout 已关闭{f' ({detail})' if detail else ''}")
            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                # 忽略 worker 误打到 stdout 的非 JSON 噪音行，继续等待协议行
                continue
            if not isinstance(msg, dict) or msg.get("id") != expected_id:
                continue
            if "error" in msg and msg["error"] is not None:
                err = msg["error"]
                raise WorkerRpcError(
                    str(err.get("code", "worker_error")),
                    str(err.get("message", "worker 返回错误")),
                    data=err.get("data") if isinstance(err.get("data"), dict) else {},
                )
            result = msg.get("result")
            return result if isinstance(result, dict) else {"value": result}

    async def _get_or_start(
        self, owner_id: OwnerId, spec: WorkerLaunchSpec
    ) -> _RunningWorker:
        """取出已运行的 worker 或在沙盒里懒启动一个新进程。"""
        key = (str(owner_id), spec.plugin_id, spec.version)
        async with self._pool_lock:
            existing = self._workers.get(key)
            if existing is not None and existing.alive():
                return existing
            if existing is not None:
                await self._close_worker(existing)
                self._workers.pop(key, None)
            worker = await self._spawn(key, spec)
            self._workers[key] = worker
            return worker

    async def _spawn(
        self, key: tuple[str, str, str], spec: WorkerLaunchSpec
    ) -> _RunningWorker:
        """为单个 ``(owner_id, plugin_id, version)`` 建独立沙盒并启动子进程。"""
        workdir = await asyncio.to_thread(self._make_workdir, key)
        pypath = await asyncio.to_thread(_prepare_pypath, workdir)
        readable = (*runtime_readable_roots(), *spec.readable_roots)
        unreadable = (*self._unreadable_roots, *spec.unreadable_roots)
        handle = await self._sandboxes.open_directory(
            workdir,
            readable_roots=readable,
            unreadable_roots=unreadable,
            network=spec.network,
        )
        env = handle.process_env()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(pypath)
        for env_key, env_val in spec.extra_env:
            env[env_key] = env_val
        cmd_line = " ".join(_quote_arg(arg) for arg in spec.argv)
        cmd_spec = taifeng.CommandSpec(
            command=cmd_line,
            shell=False,
            cwd=handle.workspace_inside,
            env=env,
            stdin=True,
        )
        try:
            process = await handle.executor.start(cmd_spec)
        except Exception:
            await handle.close()
            await asyncio.to_thread(shutil.rmtree, workdir, True)
            raise
        return _RunningWorker(
            key=key,
            handle=handle,
            process=process,
            workdir=workdir,
            lock=asyncio.Lock(),
            last_used=self._clock(),
            spec=spec,
        )

    def _make_workdir(self, key: tuple[str, str, str]) -> Path:
        """为 worker 创建隔离的临时工作目录。"""
        if self._workspace_root is not None:
            base = self._workspace_root / key[0]
            base.mkdir(parents=True, exist_ok=True)
            return Path(tempfile.mkdtemp(prefix=f"wrk_{key[1]}_", dir=str(base)))
        return Path(tempfile.mkdtemp(prefix=f"xuanpu_wrk_{key[1]}_"))

    async def _drop(self, key: tuple[str, str, str]) -> None:
        """摘除并销毁指定键的 worker。"""
        async with self._pool_lock:
            worker = self._workers.pop(key, None)
        if worker is not None:
            await self._close_worker(worker)

    @staticmethod
    async def _close_worker(worker: _RunningWorker) -> None:
        """强杀进程组、关闭沙盒并删除临时工作区。"""
        with contextlib.suppress(Exception):
            kill_process_group(worker.process)
        with contextlib.suppress(Exception):
            await worker.handle.close()
        await asyncio.to_thread(shutil.rmtree, worker.workdir, True)

    async def evict_idle(self) -> list[tuple[str, str, str]]:
        """回收空闲超过 ``idle_seconds`` 的 worker，返回被回收的键列表。"""
        now = self._clock()
        stale: list[_RunningWorker] = []
        async with self._pool_lock:
            for key, worker in list(self._workers.items()):
                if not worker.alive() or now - worker.last_used >= self._idle_seconds:
                    stale.append(self._workers.pop(key))
        for worker in stale:
            await self._close_worker(worker)
        return [worker.key for worker in stale]

    async def stop_plugin(self, owner_id: OwnerId, plugin_id: str) -> None:
        """停止指定主人某个插件的全部版本 worker。"""
        target_owner = str(owner_id)
        to_close: list[_RunningWorker] = []
        async with self._pool_lock:
            for key in [k for k in self._workers if k[0] == target_owner and k[1] == plugin_id]:
                to_close.append(self._workers.pop(key))
        for worker in to_close:
            await self._close_worker(worker)

    async def stop_owner(self, owner_id: OwnerId) -> None:
        """停止指定主人名下的全部活跃 worker（注销主人时调用）。"""
        target_owner = str(owner_id)
        to_close: list[_RunningWorker] = []
        async with self._pool_lock:
            for key in [k for k in self._workers if k[0] == target_owner]:
                to_close.append(self._workers.pop(key))
        for worker in to_close:
            await self._close_worker(worker)

    async def close(self) -> None:
        """停机时回收全部活跃 worker。"""
        async with self._pool_lock:
            all_workers = list(self._workers.values())
            self._workers.clear()
        for worker in all_workers:
            await self._close_worker(worker)


def _prepare_pypath(workdir: Path) -> Path:
    """在沙盒工作区内建受控 ``_pypath`` 视图，仅暴露白名单包目录的符号链接。"""
    pypath = workdir / "_pypath"
    pypath.mkdir(parents=True, exist_ok=True)
    for name in ("plugins", "spec", "server"):
        target = _REPO_ROOT / name
        link = pypath / name
        if target.exists() and not link.exists():
            link.symlink_to(target, target_is_directory=True)
    return pypath


def _quote_arg(arg: str) -> str:
    """对 ``shlex.split`` 安全的参数转义。"""
    import shlex

    return shlex.quote(arg)
