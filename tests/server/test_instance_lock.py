"""第一版单实例的强制：同一数据目录（或同一控制面库）上第二个实例拿不到锁就拒绝启动。

锁本身是 ``server/kernel/runtime/instance_guard.py`` 的单实例守卫（数据目录用 ``fcntl.flock``，
Postgres 控制面用会话级咨询锁）；这里钉住第一版要的两件事：抢不到时抛 ``InstanceLockHeld``、
消息说清是哪个数据目录（或哪个库），以及进程退出（不论是否走到正常关闭）后锁随之释放。
"""

from __future__ import annotations

import asyncio
import re
import secrets
import subprocess
import sys
from typing import TYPE_CHECKING

import asyncpg
import pytest

from server.kernel.errors import ConflictError
from server.kernel.runtime.instance_guard import (
    LOCK_KEEPALIVES,
    FileInstanceGuard,
    InstanceLockHeld,
    PostgresInstanceGuard,
)

if TYPE_CHECKING:
    from pathlib import Path


async def test_second_instance_refuses(tmp_path: Path) -> None:
    """同一数据目录第二次拿锁抛 ``InstanceLockHeld``，消息里有数据目录；它仍是冲突错误。"""
    first, second = FileInstanceGuard(tmp_path), FileInstanceGuard(tmp_path)
    await first.acquire()
    try:
        with pytest.raises(InstanceLockHeld, match=re.escape(str(tmp_path))) as caught:
            await second.acquire()
        assert isinstance(caught.value, ConflictError)
    finally:
        await first.close()
        await second.close()


async def test_lock_released_on_exit(tmp_path: Path) -> None:
    """正常关闭释放锁；另一个进程拿着锁直接退出（不走关闭）时，锁也随进程一起释放。"""
    guard = FileInstanceGuard(tmp_path)
    await guard.acquire()
    await guard.close()
    child = (
        "import asyncio, sys\n"
        "from pathlib import Path\n"
        "from server.kernel.runtime.instance_guard import FileInstanceGuard\n"
        "guard = FileInstanceGuard(Path(sys.argv[1]))\n"
        "asyncio.run(guard.acquire())\n"
        "print('held', flush=True)\n"
        "sys.stdin.read()\n"  # 拿着锁等父进程放它走，退出时不调 close
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", child, str(tmp_path),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdout is not None and process.stdin is not None
    assert (await asyncio.wait_for(process.stdout.readline(), 30)).strip() == b"held"
    contender = FileInstanceGuard(tmp_path)
    with pytest.raises(InstanceLockHeld):
        await contender.acquire()
    process.stdin.close()
    assert await asyncio.wait_for(process.wait(), 30) == 0
    await contender.acquire()
    await contender.close()


async def test_postgres_second_instance_names_database(postgres_dsn: str) -> None:
    """Postgres 控制面复用会话级咨询锁：第二个实例抛 ``InstanceLockHeld``，消息里有库名与命名空间。"""
    async def connect() -> asyncpg.Connection:
        return await asyncpg.connect(postgres_dsn)
    scope = "lock_" + secrets.token_hex(6)
    first, second = PostgresInstanceGuard(connect, scope), PostgresInstanceGuard(connect, scope)
    await first.acquire()
    try:
        probe = await connect()
        try:
            database = await probe.fetchval("SELECT current_database()")
        finally:
            await probe.close()
        with pytest.raises(InstanceLockHeld) as caught:
            await second.acquire()
        assert database in caught.value.message and scope in caught.value.message
    finally:
        await first.close()
        await second.close()


async def test_postgres_holder_pid_and_keepalives(postgres_dsn: str) -> None:
    """拿不到锁时消息里点出持锁会话在 ``pg_stat_activity`` 里的 pid（不带凭据）；锁连接设了 TCP
    保活（宿主机死掉时服务端探测到断连、回收会话、锁随之释放），值是守卫自己设的。

    测试库走 Unix 套接字，``SHOW`` 在套接字连接上恒读 0，所以看 ``pg_settings`` 的来源与守卫常量。
    """
    async def connect() -> asyncpg.Connection:
        return await asyncpg.connect(postgres_dsn)
    scope = "lock_" + secrets.token_hex(6)
    first, second = PostgresInstanceGuard(connect, scope), PostgresInstanceGuard(connect, scope)
    await first.acquire()
    try:
        held = first._connection
        assert held is not None
        holder = await held.fetchval("SELECT pg_backend_pid()")
        rows = await held.fetch("SELECT name, source FROM pg_settings WHERE name = ANY($1::text[])",
                                list(LOCK_KEEPALIVES))
        assert {r["name"]: r["source"] for r in rows} == dict.fromkeys(LOCK_KEEPALIVES, "session")
        assert all(int(v) > 0 for v in LOCK_KEEPALIVES.values())
        with pytest.raises(InstanceLockHeld) as caught:
            await second.acquire()
        message = caught.value.message
        assert f"pid {holder}" in message, message
        assert "postgres@" not in message and "password" not in message
    finally:
        await first.close()
        await second.close()
