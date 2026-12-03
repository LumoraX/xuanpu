"""测试用的 Postgres：设置 ``XUANPU_TEST_PG_DSN`` 用已有服务，否则用 Docker 临时拉起一个。

两者都没有时，要 ``postgres_dsn`` 的用例跳过（原因写「没有可用的 Postgres」）。已有服务须装有
pgvector 扩展（控制面迁移要用）。各测试目录的 conftest 从这里引入 ``postgres_dsn``，夹具名不变。
"""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import time
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

PG_IMAGE = "pgvector/pgvector:pg16"


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """运行 docker 命令。"""
    docker = shutil.which("docker")
    assert docker is not None
    return subprocess.run(  # noqa: S603 —— 参数全部来自测试代码
        [docker, *args], capture_output=True, text=True, timeout=300, check=check
    )


def _docker_available() -> bool:
    """本机是否有可用的 Docker 守护进程。"""
    if shutil.which("docker") is None:
        return False
    try:
        return _docker("info", "--format", "{{.ServerVersion}}", check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _start_postgres() -> tuple[str, str | None] | None:
    """取得一个 Postgres，返回 ``(连接串, 临时容器名)``；拿不到返回 None。"""
    dsn = os.environ.get("XUANPU_TEST_PG_DSN")
    if dsn:
        return dsn, None
    if not _docker_available():
        return None
    name = "xuanpu-pg-" + secrets.token_hex(4)
    _docker(
        "run", "--detach", "--rm", "--name", name,
        "--env", "POSTGRES_PASSWORD=test", "--env", "POSTGRES_DB=test",
        "--publish", "127.0.0.1::5432", "--label", "xuanpu.test=1",
        PG_IMAGE,
    )  # fmt: skip
    deadline = time.monotonic() + 90
    probe = ["exec", name, "pg_isready", "--host", "127.0.0.1", "--username", "postgres"]
    while _docker(*probe, check=False).returncode != 0:
        if time.monotonic() > deadline:
            _docker("rm", "--force", name, check=False)
            raise RuntimeError("Postgres 在 90s 内未就绪")
        time.sleep(0.5)
    mapping = _docker("port", name, "5432/tcp").stdout.strip().splitlines()[0]
    port = int(mapping.rsplit(":", 1)[1])
    return f"postgresql://postgres:test@127.0.0.1:{port}/test", name


@pytest.fixture(scope="session")
def postgres_dsn() -> Iterator[str]:
    """整个测试会话共用的 Postgres。"""
    started = _start_postgres()
    if started is None:
        pytest.skip("没有可用的 Postgres：未设置 XUANPU_TEST_PG_DSN，也没有 Docker")
    dsn, container = started
    try:
        yield dsn
    finally:
        if container is not None:
            _docker("rm", "--force", "--volumes", container, check=False)
