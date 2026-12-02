"""单人自托管验收第 2 条：``kill -9`` 之后主人、会话、文档、事件、密钥、用量全部还在（L2 设计稿第 6 节）。

子进程在 ``<tmp>/xuanpu.db`` 上同时开核心存储（``SqliteStorage``）与 SQLite 控制面，写完打印 ``READY``
后睡着；父进程读到 ``READY`` 就 ``SIGKILL`` 它，再在本进程重开两者逐项读回。另一个子进程停在事务
中途被杀：重开后那次写不在，库也没有被残留的写锁卡住。
"""

from __future__ import annotations

import asyncio
import base64
import os
import signal
import sys
from typing import TYPE_CHECKING

from server.kernel.owner.tenancy import Tenant
from server.kernel.scope import OWNER_LABEL
from server.kernel.secrets import EncryptedVault, generate_master_key
from server.kernel.storage.controlplane.sqlite import SqliteControlPlane
from server.kernel.storage.sqlite import SqliteStorage
from tests.fakes.events import Happened as _Happened  # noqa: F401  导入即登记测试事件
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

MIGRATION_SETS = ("core", "selfhost")
"""核心存储迁的集合：与控制面共用一个库文件。"""

OWNER = scope_for("own_a")
DAY = "2026-11-30"

CHILD = r'''
import asyncio, base64, os, sys, time, traceback
from pathlib import Path

from server.kernel.owner.tenancy import Tenant
from server.kernel.scope import OWNER_LABEL
from server.kernel.secrets import EncryptedVault
from server.kernel.storage.controlplane.models import SessionRecord
from server.kernel.storage.controlplane.sqlite import SqliteControlPlane
from server.kernel.storage.sqlite import SqliteStorage
from tests.fakes.events import Happened  # 导入即登记测试事件
from tests.fakes.scope import scope_for


async def main() -> None:
    db, mode, key = Path(sys.argv[1]), sys.argv[2], base64.b64decode(sys.argv[3])
    storage = await SqliteStorage.open(db, blob_dir=db.parent / "blobs",
                                       migration_sets=("core", "selfhost"))
    control = await SqliteControlPlane.open(db)
    owner = scope_for("own_a")
    if mode == "full":
        await control.create_tenant(Tenant("acme", "Acme", created_at=1.0))
        await control.create_session(SessionRecord(
            session_id="ses_1", tenant_id="acme", package="pkg", version="1.0.0", entry="main",
            created_at=2.0, updated_at=2.0, created_by="user:usr_a", user_id="usr_a"))
        vault = EncryptedVault(control, keys={"k1": key}, primary="k1")
        await vault.put("acme", "model-key", "sk-secret-value", actor="user:usr_a")
        await control.add_usage("acme", "2026-11-30", input_tokens=3, output_tokens=4,
                                total_tokens=7, turns=1)
        async with storage.unit_of_work(owner) as uow:
            await uow.documents.put(owner, "notes", "n1", {"text": "买菜"}, label=OWNER_LABEL,
                                    expected_version=None)
            uow.events.append("test.Happened", {"k": 1}, label=OWNER_LABEL)
        print("READY", flush=True)
        time.sleep(60)
    else:
        async with storage.unit_of_work(owner) as uow:
            await uow.documents.put(owner, "notes", "n2", {"text": "半截"}, label=OWNER_LABEL,
                                    expected_version=None)
            uow.events.append("test.Happened", {"k": 2}, label=OWNER_LABEL)
            # 文档已经写进事务、还没提交：停在这里等着被杀
            print("READY", flush=True)
            time.sleep(60)


try:
    asyncio.run(main())
except BaseException:
    # aiosqlite 的连接线程不是守护线程，没关库就抛错时进程退不掉：打出原因后立即退出
    traceback.print_exc()
    sys.stderr.flush()
    os._exit(2)
'''
"""子进程脚本：``full`` 写完全部再睡；``mid`` 停在事务中途睡。"""


async def _run_and_kill(db: Path, mode: str, key: bytes) -> None:
    """起子进程，读到 ``READY`` 就 ``SIGKILL``；子进程先退出或 60 秒没就绪时失败并带上它的标准错误。"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", CHILD, str(db), mode, base64.b64encode(key).decode(),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=dict(os.environ))
    assert process.stdout is not None and process.stderr is not None
    try:
        try:
            async with asyncio.timeout(60):
                line = await process.stdout.readline()
        except TimeoutError:
            line = "<60 秒内没有输出>".encode()
        if line.strip() != b"READY":
            if process.returncode is None:
                process.kill()
            error = await process.stderr.read()
            raise AssertionError(f"子进程没有就绪：{line!r}\n{error.decode()[-4000:]}")
        os.kill(process.pid, signal.SIGKILL)
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()
    assert process.returncode == -signal.SIGKILL, "须是被 SIGKILL 终止，而不是正常退出"


async def _reopen(db: Path) -> tuple[SqliteStorage, SqliteControlPlane]:
    """在本进程重开核心存储与控制面（同一个库文件）。"""
    storage = await SqliteStorage.open(db, blob_dir=db.parent / "blobs",
                                       migration_sets=MIGRATION_SETS)
    return storage, await SqliteControlPlane.open(db)


async def test_kill_9_keeps_everything(tmp_path: Path) -> None:
    """写完后被 ``kill -9``：主人、会话、密钥（能解开）、用量、文档、事件全部读得回。"""
    db, key = tmp_path / "xuanpu.db", generate_master_key()
    await _run_and_kill(db, "full", key)
    storage, control = await _reopen(db)
    try:
        tenant = await control.get_tenant("acme")
        assert tenant is not None and tenant.name == "Acme" and tenant.status == "active"
        assert await control.legacy.get_tenant("acme") == tenant  # 重开时镜像回 B 层
        session = await control.get_session("acme", "ses_1")
        assert session is not None and session.user_id == "usr_a" and session.status == "active"
        vault = EncryptedVault(control, keys={"k1": key}, primary="k1")
        assert await vault.get("acme", "model-key") == "sk-secret-value"
        usage = await control.get_usage("acme", DAY)
        assert (usage.input_tokens, usage.output_tokens, usage.total_tokens, usage.turns) == (
            3, 4, 7, 1)
        document = await storage.documents.get(OWNER, "notes", "n1")
        assert document is not None and document.body == {"text": "买菜"}
        events = await storage.read(OWNER)
        assert [(e.type, e.payload) for e in events] == [("test.Happened", {"k": 1})]
    finally:
        await storage.close()
        await control.close()


async def test_kill_9_mid_transaction_leaves_nothing(tmp_path: Path) -> None:
    """事务中途被 ``kill -9``：那次写的文档与事件都不在；库没被卡住，两边都还能写。"""
    db = tmp_path / "xuanpu.db"
    await _run_and_kill(db, "mid", generate_master_key())
    storage, control = await _reopen(db)
    try:
        assert await storage.documents.get(OWNER, "notes", "n2") is None
        assert await storage.read(OWNER) == []
        # 被杀进程的写锁随进程释放：核心存储与控制面都能马上取到写事务
        async with storage.unit_of_work(OWNER) as uow:
            await uow.documents.put(OWNER, "notes", "n3", {"text": "重来"}, label=OWNER_LABEL,
                                    expected_version=None)
        await control.create_tenant(Tenant("acme", "Acme", created_at=1.0))
        assert await storage.documents.get(OWNER, "notes", "n3") is not None
        assert await control.get_tenant("acme") is not None
    finally:
        await storage.close()
        await control.close()
