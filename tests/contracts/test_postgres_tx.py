"""Postgres 实现的事务机制：用假连接（不连库）核对语句次序、取消、中止、善后与版本判定。

假连接只记下收到的语句、按脚本返回值，并断言同一时刻只有一条语句在跑（asyncpg 连接的限制）。
SQL 本身对不对由 ``test_postgres_sql.py`` 与有库时的契约测试负责。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from taifeng_stores import SqlNamespace

from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.objectstore import LocalObjectStore
from server.kernel.storage.ports import BlobRef, NotFound, VersionConflict
from server.kernel.storage.postgres import PostgresStorage
from server.kernel.storage.postgres.blobs import enqueue_with_cleanup, object_key
from server.kernel.storage.postgres.connection import SET_OWNER, PgDb, PoolTimeout
from server.kernel.storage.postgres.roles import RoleSetupError, check_role_row
from tests.contracts.storage_suite import A, B

if TYPE_CHECKING:
    from pathlib import Path

NS = SqlNamespace(schema="s", prefix="xp_")
BEGIN = "BEGIN ISOLATION LEVEL READ COMMITTED"


class FakePgError(Exception):
    """假连接上语句失败。"""


class FakeDeadlock(FakePgError):
    """假连接上的死锁（SQLSTATE 40P01）。"""

    sqlstate = "40P01"


class FakeSerialization(FakePgError):
    """假连接上的串行化失败（SQLSTATE 40001）。"""

    sqlstate = "40001"


class FakeConn:
    """假的 asyncpg 连接：记语句、按脚本返回、可在某条语句上停住或失败。"""

    def __init__(self) -> None:
        """空日志，不在事务里。"""
        self.log: list[str] = []
        self.args: list[tuple[Any, ...]] = []
        self.values: list[Any] = []
        """``fetchval`` 依次返回的值；用完返回 None。"""
        self.in_tx = False
        self.busy = False
        self.fail_prefix: str | None = None
        self.fail_error: type[Exception] = FakePgError
        self.commit_status = "COMMIT"
        self.gate_prefix: str | None = None
        self.gate = asyncio.Event()
        self.reached = asyncio.Event()

    async def _op(self, sql: str, args: tuple[Any, ...]) -> None:
        """跑一条语句：断言没有并发，按需停住或失败。"""
        assert not self.busy, "同一条连接上并发执行了两条语句"
        self.busy = True
        try:
            self.log.append(sql)
            self.args.append(args)
            if self.gate_prefix is not None and sql.startswith(self.gate_prefix):
                self.reached.set()
                await self.gate.wait()
            await asyncio.sleep(0)
            if self.fail_prefix is not None and sql.startswith(self.fail_prefix):
                raise self.fail_error(sql)
        finally:
            self.busy = False

    async def execute(self, sql: str, *args: Any) -> str:
        """执行；BEGIN / COMMIT / ROLLBACK 改事务状态。"""
        await self._op(sql, args)
        if sql.startswith("BEGIN"):
            self.in_tx = True
            return "BEGIN"
        if sql == "COMMIT":
            self.in_tx = False
            return self.commit_status
        if sql == "ROLLBACK":
            self.in_tx = False
            return "ROLLBACK"
        return "OK"

    async def fetchval(self, sql: str, *args: Any) -> Any:
        """按脚本返回下一个值。"""
        await self._op(sql, args)
        return self.values.pop(0) if self.values else None

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        """总是返回空。"""
        await self._op(sql, args)
        return []

    async def executemany(self, sql: str, rows: list[tuple[Any, ...]]) -> None:
        """记下批量写的行。"""
        await self._op(sql, (rows,))

    def is_in_transaction(self) -> bool:
        """是否在事务里。"""
        return self.in_tx

    def body(self) -> list[str]:
        """去掉开头 BEGIN 与声明主人两句之后的语句。"""
        assert self.log[:2] == [BEGIN, SET_OWNER]
        return self.log[2:]


class FakePool:
    """假的连接池：总是给同一条假连接，记还回次数。"""

    def __init__(self, conn: FakeConn) -> None:
        """记下连接。"""
        self.conn = conn
        self.released = 0
        self.timeouts: list[float | None] = []

    async def acquire(self, *, timeout: float | None = None) -> FakeConn:
        """取连接；记下时限。"""
        self.timeouts.append(timeout)
        return self.conn

    async def release(self, conn: FakeConn) -> None:
        """还连接；还的时候不能还在事务里。"""
        assert not conn.in_tx, "连接带着没结束的事务还回池里"
        self.released += 1


def _db() -> tuple[PgDb, FakeConn, FakePool]:
    """一个接在假连接池上的 ``PgDb``。"""
    conn = FakeConn()
    pool = FakePool(conn)
    return PgDb(pool, NS), conn, pool  # type: ignore[arg-type]


async def test_open_tx_begins_read_committed_and_declares_owner() -> None:
    """开事务：READ COMMITTED，紧接着在事务内声明主人。"""
    db, conn, _ = _db()
    tx = await db.open_tx("own_a")
    assert conn.log == [BEGIN, SET_OWNER]
    assert conn.args[1] == ("own_a",)
    assert tx.is_open


async def test_queued_statements_run_in_order_before_commit() -> None:
    """结束前已入队的语句按序在 COMMIT 之前执行，且不并发；连接还回池里。"""
    db, conn, pool = _db()
    tx = await db.open_tx("own_a")
    first, second = tx.submit("fetchval", "S1"), tx.submit("execute", "S2")
    assert await db.close_tx(tx, True) == (None, False)
    await asyncio.gather(first, second)
    assert conn.body() == ["S1", "S2", "COMMIT"]
    assert pool.released == 1
    with pytest.raises(RuntimeError, match="事务已结束"):
        tx.submit("fetchval", "S3")


async def test_statement_queued_behind_the_end_is_rejected_without_touching_conn() -> None:
    """排在结束动作之后才拿到锁的语句抛「事务已结束」，不在连接上执行。"""
    db, conn, _ = _db()
    tx = await db.open_tx("own_a")
    ending = asyncio.create_task(tx.end(True))
    late = tx.submit("fetchval", "LATE")  # 结束动作还没开始跑，门还开着
    await ending
    with pytest.raises(RuntimeError, match="事务已结束"):
        await late
    assert "LATE" not in conn.log


async def test_failed_statement_makes_commit_roll_back_and_raise() -> None:
    """事务里有语句在库里失败：提交时直接回滚并抛错，不发 COMMIT（库会悄悄回滚）。"""
    db, conn, pool = _db()
    conn.fail_prefix = "BAD"
    tx = await db.open_tx("own_a")
    with pytest.raises(FakePgError):
        await tx.fetchval("BAD")
    with pytest.raises(RuntimeError, match="中止"):
        await tx.fetchval("AFTER")
    with pytest.raises(RuntimeError, match="中止"):
        await db.close_tx(tx, True)
    assert conn.body() == ["BAD", "ROLLBACK"]
    assert pool.released == 1


async def test_commit_that_did_not_commit_raises() -> None:
    """``COMMIT`` 返回的状态不是 COMMIT（库把它当回滚）：抛错。"""
    db, conn, _ = _db()
    conn.commit_status = "ROLLBACK"
    tx = await db.open_tx("own_a")
    with pytest.raises(RuntimeError, match="提交没有生效"):
        await db.close_tx(tx, True)


async def test_cancelled_caller_waits_for_its_statement() -> None:
    """调用方在语句执行中被取消：等语句跑完再抛取消，事务没被中止，照常提交。"""
    db, conn, _ = _db()
    conn.gate_prefix = "SLOW"
    tx = await db.open_tx("own_a")
    caller = asyncio.create_task(tx.fetchval("SLOW"))
    await asyncio.wait_for(conn.reached.wait(), 5)
    caller.cancel()
    await asyncio.sleep(0.01)
    assert not caller.done()  # 还在等语句
    conn.gate.set()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert not tx.failed
    await db.close_tx(tx, True)
    assert conn.body() == ["SLOW", "COMMIT"]


async def test_cancel_during_commit_still_commits_and_reports_cancel() -> None:
    """提交中被取消：提交照样完成，``close_tx`` 返回「被取消」交给调用方重抛。"""
    db, conn, pool = _db()
    conn.gate_prefix = "COMMIT"
    tx = await db.open_tx("own_a")
    closing = asyncio.create_task(db.close_tx(tx, True))
    await asyncio.wait_for(conn.reached.wait(), 5)
    closing.cancel()
    await asyncio.sleep(0.01)
    conn.gate.set()
    assert await closing == (None, True)
    assert conn.body() == ["COMMIT"]
    assert pool.released == 1


async def test_write_outside_unit_of_work_commits_or_rolls_back_with_cleanup() -> None:
    """事务外的单次写：正常退出提交并跑提交后动作；出错回滚并跑回滚后动作。"""
    db, conn, _ = _db()
    ran: list[str] = []

    async def mark(tag: str) -> None:
        """记一笔。"""
        ran.append(tag)

    async with db.write("own_a") as tx:
        tx.add_commit(lambda: mark("commit"))
        tx.add_rollback(lambda: mark("rollback"))
        await tx.execute("W1")
    assert ran == ["commit"]
    with pytest.raises(FakePgError):
        async with db.write("own_a") as tx:
            tx.add_rollback(lambda: mark("rollback"))
            raise FakePgError("boom")
    assert ran == ["commit", "rollback"]
    assert conn.log[-2:] == [SET_OWNER, "ROLLBACK"]


async def test_write_inside_unit_of_work_joins_and_checks_owner() -> None:
    """有事务时写直接并入（不再 BEGIN）；别的主人抛 ValueError。"""
    db, conn, _ = _db()
    tx = await db.open_tx("own_a")
    db.active.set(tx)
    async with db.write("own_a") as joined:
        assert joined is tx
    db.check_owner("own_a")
    with pytest.raises(ValueError, match="作用域"):
        db.check_owner("own_b")
    assert conn.log.count(BEGIN) == 1


async def test_enqueue_with_cleanup_follows_statement_and_transaction() -> None:
    """语句成功且提交 → if_applied；事务回滚 → if_dropped；语句失败 → 整个事务回滚，if_dropped。"""
    ran: list[str] = []

    async def applied() -> None:
        """记 applied。"""
        ran.append("applied")

    async def dropped() -> None:
        """记 dropped。"""
        ran.append("dropped")

    for commit, fail, expected in [(True, False, "applied"), (False, False, "dropped"),
                                   (True, True, "dropped")]:
        db, conn, _ = _db()
        conn.fail_prefix = "BAD" if fail else None
        tx = await db.open_tx("own_a")
        stmt = enqueue_with_cleanup(tx, "BAD STMT" if fail else "STMT", (),
                                    if_applied=applied, if_dropped=dropped)
        await asyncio.gather(stmt, return_exceptions=True)
        committed = False
        try:
            await db.close_tx(tx, commit)
            committed = commit
        except RuntimeError:
            assert fail
        await tx.finish(committed)
        assert ran.pop() == expected
    db, _, _ = _db()
    tx = await db.open_tx("own_a")
    await db.close_tx(tx, True)
    with pytest.raises(RuntimeError, match="事务已结束"):
        enqueue_with_cleanup(tx, "STMT", (), if_applied=applied, if_dropped=dropped)
    assert tx.on_commit == [] and tx.on_rollback == []


def _storage(tmp_path: Path) -> tuple[PostgresStorage, FakeConn]:
    """接在假连接池上的存储。"""
    conn = FakeConn()
    storage = PostgresStorage(FakePool(conn), NS,  # type: ignore[arg-type]
                              blobs=LocalObjectStore(tmp_path / "objects"))
    return storage, conn


async def test_unit_of_work_version_outcomes(tmp_path: Path) -> None:
    """新建没插进去 → VersionConflict；改写 0 行再查不存在 → NotFound，存在 → VersionConflict。"""
    storage, conn = _storage(tmp_path)
    async with storage.unit_of_work(A) as uow:
        conn.values = [None]
        with pytest.raises(VersionConflict, match="已存在"):
            await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
        conn.values = [None, None]
        with pytest.raises(NotFound):
            await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=1)
        conn.values = [None, 3]
        with pytest.raises(VersionConflict, match="版本是 3"):
            await uow.documents.delete(A, "c", "x", expected_version=1)
        conn.values = [2]
        doc = await uow.documents.put(A, "c", "x", {"v": 1}, label=OWNER_LABEL,
                                      expected_version=1)
        assert (doc.version, doc.body) == (2, {"v": 1})
        with pytest.raises(ValueError, match="作用域"):
            await uow.documents.get(B, "c", "x")
        with pytest.raises(RuntimeError, match="嵌套"):
            async with storage.unit_of_work(A):
                pass
    assert conn.log[-1] == "COMMIT"


async def test_events_get_contiguous_seq_and_notify(tmp_path: Path) -> None:
    """三条事件：按 seq 表返回的最大值倒推出连续的 seq，提交后回调（主人，最大 seq）。"""
    storage, conn = _storage(tmp_path)
    calls: list[tuple[str, int]] = []
    storage.on_commit(lambda owner, seq: calls.append((owner, seq)))
    async with storage.unit_of_work(A) as uow:
        for _ in range(3):
            uow.events.append("test.Happened", {"k": 1}, label=OWNER_LABEL)
        conn.values = [7]
    seq_sql, insert_sql, commit = conn.body()
    assert "ON CONFLICT (owner_id) DO UPDATE SET last_seq = s.last_seq + EXCLUDED.last_seq" in (
        seq_sql)
    assert conn.args[2] == (A.owner_id, 3)
    rows = conn.args[3][0]
    assert [r[1] for r in rows] == [5, 6, 7]
    assert commit == "COMMIT"
    assert calls == [(A.owner_id, 7)]


async def test_rolled_back_unit_of_work_writes_no_events(tmp_path: Path) -> None:
    """回滚：不分配 seq、不写事件、不回调。"""
    storage, conn = _storage(tmp_path)
    calls: list[int] = []
    storage.on_commit(lambda owner, seq: calls.append(seq))
    with pytest.raises(LookupError):
        async with storage.unit_of_work(A) as uow:
            uow.events.append("test.Happened", {}, label=OWNER_LABEL)
            raise LookupError
    assert conn.body() == ["ROLLBACK"]
    assert calls == []


async def test_blob_put_in_rolled_back_unit_of_work_removes_new_object(tmp_path: Path) -> None:
    """事务里存对象后回滚：新对象被删掉；提交的覆盖则删掉被取代的旧对象。"""
    storage, conn = _storage(tmp_path)
    objects = LocalObjectStore(tmp_path / "objects")
    owner_dir = tmp_path / "objects" / "own_a"
    with pytest.raises(LookupError):
        async with storage.unit_of_work(A):
            await storage.blobs.put(A, "k", b"new", content_type="text/plain",
                                    label=OWNER_LABEL)
            assert len(list(owner_dir.iterdir())) == 1
            raise LookupError
    assert list(owner_dir.iterdir()) == []
    await objects.put(object_key("own_a", "OLD"), b"old")
    conn.values = ["OLD"]  # 查旧元数据行：指向 OLD
    async with storage.unit_of_work(A):
        await storage.blobs.put(A, "k", b"v2", content_type="text/plain", label=OWNER_LABEL)
    [left] = list(owner_dir.iterdir())
    assert left.name != "OLD" and left.read_bytes() == b"v2"


async def test_blob_delete_missing_is_not_found_and_other_owner_rejected(tmp_path: Path) -> None:
    """删不存在的对象抛 NotFound（事务外的小事务回滚）；事务里用别的主人写抛 ValueError。"""
    storage, conn = _storage(tmp_path)
    with pytest.raises(NotFound):
        await storage.blobs.delete(A, BlobRef("k", 1, "text/plain"))
    assert conn.log[-1] == "ROLLBACK"
    async with storage.unit_of_work(A):
        with pytest.raises(ValueError):
            await storage.blobs.put(B, "k", b"x", content_type="text/plain", label=OWNER_LABEL)
        with pytest.raises(ValueError):
            await storage.index.upsert(B, "memory", "m1", "预算", fields={})
    assert not (tmp_path / "objects" / "own_b").exists()


async def test_deadlock_and_serialization_failure_become_version_conflict() -> None:
    """语句上的死锁（40P01）报 VersionConflict，之后的语句与提交也报它并回滚；提交时的串行化失败
    （40001）同样报 VersionConflict。"""
    db, conn, pool = _db()
    conn.fail_prefix, conn.fail_error = "UPDATE", FakeDeadlock
    tx = await db.open_tx("own_a")
    with pytest.raises(VersionConflict) as info:
        await tx.fetchval("UPDATE x")
    assert isinstance(info.value.__cause__, FakeDeadlock)
    with pytest.raises(VersionConflict):
        await tx.fetchval("AFTER")
    with pytest.raises(VersionConflict):
        await db.close_tx(tx, True)
    assert conn.body() == ["UPDATE x", "ROLLBACK"]
    assert pool.released == 1
    db, conn, _ = _db()
    conn.fail_prefix, conn.fail_error = "COMMIT", FakeSerialization
    tx = await db.open_tx("own_a")
    with pytest.raises(VersionConflict):
        await db.close_tx(tx, True)
    assert conn.body() == ["COMMIT", "ROLLBACK"]


async def test_other_database_errors_are_not_conflicts() -> None:
    """别的库错误照原样抛出，提交报「中止」的 RuntimeError，不冒充版本冲突。"""
    db, conn, _ = _db()
    conn.fail_prefix = "BAD"
    tx = await db.open_tx("own_a")
    with pytest.raises(FakePgError):
        await tx.fetchval("BAD")
    with pytest.raises(RuntimeError, match="中止"):
        await db.close_tx(tx, True)


def _role_row(*, owner_bypasses: bool = True, runtime_super: bool = False,
              runtime_bypassrls: bool = False) -> dict[str, Any]:
    """``ROLE_QUERY`` 的一行。"""
    return {"owner_name": "migrator", "owner_bypasses": owner_bypasses,
            "runtime_name": "app", "runtime_super": runtime_super,
            "runtime_bypassrls": runtime_bypassrls}


def test_role_row_check() -> None:
    """属主能绕过、运行时角色不能绕过才通过；否则报错说清是哪个角色、缺什么或多了什么。"""
    check_role_row(_role_row(), "f")
    with pytest.raises(RoleSetupError, match="还没执行"):
        check_role_row(None, "f")
    with pytest.raises(RoleSetupError, match="'migrator'.*BYPASSRLS"):
        check_role_row(_role_row(owner_bypasses=False), "f")
    with pytest.raises(RoleSetupError, match="'app' 有 SUPERUSER"):
        check_role_row(_role_row(runtime_super=True), "f")
    with pytest.raises(RoleSetupError, match="'app' 有 SUPERUSER、BYPASSRLS"):
        check_role_row(_role_row(runtime_super=True, runtime_bypassrls=True), "f")
    with pytest.raises(RoleSetupError, match="'app' 有 BYPASSRLS"):
        check_role_row(_role_row(runtime_bypassrls=True), "f")


async def test_acquire_passes_timeout_and_reports_pool_timeout() -> None:
    """取连接带时限；池在时限内给不出连接时报 PoolTimeout，不挂着。"""
    db, _, pool = _db()
    async with db.write(A.owner_id):
        pass
    assert pool.timeouts == [10.0]

    class StuckPool(FakePool):
        """永远给不出连接的池。"""

        async def acquire(self, *, timeout: float | None = None) -> FakeConn:
            """时限一到就像 asyncpg 那样抛 TimeoutError。"""
            raise TimeoutError

    stuck = PgDb(StuckPool(FakeConn()), NS, acquire_timeout=0.5)  # type: ignore[arg-type]
    with pytest.raises(PoolTimeout, match="0.5 秒"):
        async with stuck.write(A.owner_id):
            pass
    with pytest.raises(ValueError, match="正数"):
        PgDb(pool, NS, acquire_timeout=0)  # type: ignore[arg-type]
