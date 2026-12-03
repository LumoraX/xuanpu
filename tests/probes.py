"""外部服务的快速探测。

每个探测返回 ``str | None``：None 表示可用，字符串是跳过原因。探测都带短超时，
在没有 Docker、没有 Postgres、禁止监听本机端口的机器上也要几秒内返回，不能挂住。
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlparse

PG_DSN_ENV = "XUANPU_TEST_PG_DSN"
_NETWORK_PROBE_HOST = ("pypi.org", 443)


def _tcp_reachable(host: str, port: int, timeout: float) -> str | None:
    """在限定时间内尝试 TCP 连接；返回 None 表示连得上，否则返回原因。

    DNS 解析不受 socket 超时约束，所以放进守护线程，主线程只等 ``timeout`` 秒。
    """
    outcome: list[str | None] = []

    def attempt() -> None:
        """连接并把结果写进 outcome。"""
        try:
            with socket.create_connection((host, port), timeout=timeout):
                outcome.append(None)
        except OSError as exc:
            outcome.append(f"{host}:{port} 连不上（{exc}）")

    worker = threading.Thread(target=attempt, daemon=True)
    worker.start()
    worker.join(timeout + 0.5)
    if not outcome:
        return f"{host}:{port} 连接超时"
    return outcome[0]


def probe_docker() -> str | None:
    """本机是否有可用的 Docker 守护进程。"""
    docker = shutil.which("docker")
    if docker is None:
        return "没有 docker 命令"
    try:
        done = subprocess.run(  # noqa: S603 —— 参数固定
            [docker, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker 守护进程不可用（{exc}）"
    if done.returncode != 0:
        return "docker 守护进程不可用"
    return None


def probe_postgres() -> str | None:
    """是否有 Postgres 可用：设置了 DSN 就探它的端口，否则看能不能用 Docker 临时拉起。"""
    dsn = os.environ.get(PG_DSN_ENV)
    if not dsn:
        docker_reason = probe_docker()
        if docker_reason is None:
            return None
        return f"没有可用的 Postgres：未设置 {PG_DSN_ENV}，且 {docker_reason}"
    reason = _postgres_reachable(dsn)
    return None if reason is None else f"{PG_DSN_ENV} 指向的 Postgres 不可达：{reason}"


def _postgres_reachable(dsn: str) -> str | None:
    """按 libpq 的写法找出 DSN 指向的地址并探一次。

    查询串里的 ``host``、``port`` 优先于网址里的主机与端口（asyncpg 与 libpq 都这样解析）；
    ``host`` 是以 ``/`` 开头的目录时走 Unix 套接字 ``<目录>/.s.PGSQL.<端口>``。
    """
    parsed = urlparse(dsn)
    query = parse_qs(parsed.query)
    host = query["host"][0] if "host" in query else parsed.hostname or "127.0.0.1"
    port = int(query["port"][0]) if "port" in query else parsed.port or 5432
    if host.startswith("/"):
        return _unix_reachable(f"{host}/.s.PGSQL.{port}", 2.0)
    return _tcp_reachable(host, port, 2.0)


def _unix_reachable(path: str, timeout: float) -> str | None:
    """在限定时间内连一次 Unix 套接字；返回 None 表示连得上，否则返回原因。"""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(path)
    except OSError as exc:
        return f"{path} 连不上（{exc}）"
    return None


def probe_local_port() -> str | None:
    """能否在本机回环地址上监听端口（moto server、本地 HTTP 服务要用）。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(1)
    except OSError as exc:
        return f"不能监听本机端口（{exc}）"
    return None


def probe_network() -> str | None:
    """能否访问外网（PyPI 等）。"""
    return _tcp_reachable(*_NETWORK_PROBE_HOST, 2.0)


def probe_sandbox() -> str | None:
    """本机进程沙盒（macOS ``sandbox-exec`` / Linux ``bwrap``）能否真的套上。

    沙盒里再套沙盒（例如在 Seatbelt 里跑测试）会被系统拒绝，所以不能只看命令在不在，
    要真跑一条最宽松的策略。
    """
    if sys.platform == "darwin":
        argv = ["sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/true"]
    else:
        argv = ["bwrap", "--ro-bind", "/", "/", "/bin/true"]
    exe = shutil.which(argv[0])
    if exe is None:
        return f"没有 {argv[0]} 命令"
    try:
        done = subprocess.run(  # noqa: S603 —— 参数固定
            [exe, *argv[1:]], capture_output=True, timeout=5, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"{argv[0]} 不可用（{exc}）"
    if done.returncode != 0:
        return f"{argv[0]} 套不上沙盒（可能已在沙盒里运行）"
    return None
