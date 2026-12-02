"""提交段的测试：取消与提交互斥、跨进程取消、停机、进程死在提交段、写回执丢失、超时与清扫。"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING

import pytest

from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.api import JobSpec
from server.contexts.workshop.application import execution
from server.kernel.errors import ConflictError
from server.kernel.scope import Actor, Label
from tests.server.workshop.support import (
    A,
    ScriptedExecutor,
    Step,
    StoreHook,
    crash_copy,
    deliver,
    hooked,
    idle,
    make_workshop,
    md,
    serving,
    until,
)

if TYPE_CHECKING:
    from server.contexts.vault.api import ArtifactInfo
    from server.contexts.workshop.api import JobId
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.workshop.support import Workshop

MD = deliver(("周报.md", "md", md("摘要", "进展")))


async def _state(ws: Workshop, job: JobId) -> str:
    """派工当前状态。"""
    return (await ws.service.status(A, job)).state


async def test_cancel_from_other_task_after_store_waits_for_commit() -> None:
    """同进程：成果已存、还没改 accepted 时另一个任务来取消——取消等提交段做完，看到 accepted 抛冲突。"""
    hook = StoreHook()
    ws = hooked(hook)
    async with serving(ws.runner):
        job = await ws.service.dispatch(A, JobSpec("document", "x"))
        await asyncio.wait_for(hook.stored.wait(), timeout=5)
        with pytest.raises(ConflictError):
            await asyncio.wait_for(ws.service.cancel(A, job), timeout=5)
        status = await ws.service.status(A, job)
    assert status.state == "accepted"
    [ref] = await ws.vault.list(A)
    assert (await ws.vault.artifact(A, status.artifact_ids[0])).file_id == ref.id
    assert "workshop.JobCancelled" not in await ws.event_types()


async def test_cancel_before_commit_stores_nothing() -> None:
    """同进程：执行器交付后、提交段之前取消——一份成果都不存。"""
    gate = asyncio.Event()
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    ex.script(job, Step(MD, wait=gate))
    async with serving(ws.runner):
        async def running() -> bool:
            """这件活在跑。"""
            return job in ex.running
        await until(running)
        await asyncio.wait_for(ws.service.cancel(A, job), timeout=5)
    assert await _state(ws, job) == "cancelled"
    assert await ws.vault.list(A) == []


@pytest.mark.parametrize("when", ["before_store", "after_store"])
async def test_cancel_from_other_process_leaves_no_artifact(when: str) -> None:
    """另一个进程的取消抢在 accepted 之前写了终态：本进程改 accepted 撞上它，丢掉成果。"""
    gate = asyncio.Event()
    hook = StoreHook(before=gate) if when == "before_store" else StoreHook(after=gate)
    ws = hooked(hook)
    other = ws.other_process()
    async with serving(ws.runner):
        job = await ws.service.dispatch(A, JobSpec("document", "x"))
        await asyncio.wait_for((hook.entered if when == "before_store" else hook.stored).wait(),
                               timeout=5)
        await asyncio.wait_for(other.cancel(A, job), timeout=5)  # 那边没有任务，只写状态
        gate.set()
        await idle(ws.runner)  # 等本进程这件活的任务收尾
    assert await _state(ws, job) == "cancelled"
    assert await ws.vault.list(A) == []
    assert "workshop.JobAccepted" not in await ws.event_types()


async def test_shutdown_during_commit_finishes_commit() -> None:
    """提交段里工作者被停：提交段照样做完（accepted、成果在），再把取消往外抛。"""
    gate = asyncio.Event()
    hook = StoreHook(after=gate)
    ws = hooked(hook)
    serve = asyncio.create_task(ws.runner.serve())
    await asyncio.sleep(0)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    await asyncio.wait_for(hook.stored.wait(), timeout=5)
    serve.cancel()
    await asyncio.sleep(0.01)
    assert not serve.done()  # 还在等提交段
    gate.set()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(serve, timeout=5)
    assert serve.cancelled()
    status = await ws.service.status(A, job)
    assert status.state == "accepted" and len(await ws.vault.list(A)) == 1


class _CrashAfterStore(StoreHook):
    """存完成果就给存储拍快照：那一刻进程「死了」。"""

    snapshot: MemoryStorage | None = None

    async def store_artifact(self, *args: object, **kw: object) -> ArtifactInfo:
        """存完拍快照，之后照常（快照之后的事对重启后的进程不存在）。"""
        assert self.ws is not None
        info = await self.ws.vault.store_artifact(*args, **kw)  # type: ignore[arg-type]
        self.snapshot = crash_copy(self.ws)
        return info


async def test_restart_after_artifacts_stored_no_duplicate_versions() -> None:
    """存完成果、改 accepted 前死掉；恢复先丢掉第 1 次存下的成果，重做后版本只有 1、是第 2 次的字节。"""
    hook = _CrashAfterStore()
    first = hooked(hook, deliver(("周报.md", "md", md("摘要", "第一次"))))
    job = await first.service.dispatch(A, JobSpec("document", "x"))
    await idle(first.runner)
    assert hook.snapshot is not None
    second = md("摘要", "第二次")
    ws = make_workshop(executor=ScriptedExecutor(deliver(("周报.md", "md", second))),
                       storage=hook.snapshot, clock=first.clock)
    assert await _state(ws, job) == "accepting"
    await ws.runner.recover_all()
    await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert (status.state, status.attempt) == ("accepted", 2)
    [ref] = await ws.vault.list(A)
    assert ref.version == 1
    assert (await ws.vault.artifact(A, status.artifact_ids[0])).file_id == ref.id
    assert (await ws.vault.get(A, ref.id)).data == second


async def test_restart_with_different_names_leaves_no_orphans() -> None:
    """死在提交段中间，第 2 次交的成果名与第 1 次不同：第 1 次的成果在恢复时丢掉，不留孤儿。"""
    hook = _CrashAfterStore()
    first = hooked(hook, deliver(("初稿.md", "md", md("摘要"))))
    job = await first.service.dispatch(A, JobSpec("document", "x"))
    await idle(first.runner)
    assert hook.snapshot is not None
    ws = make_workshop(executor=ScriptedExecutor(deliver(("定稿.md", "md", md("摘要")))),
                       storage=hook.snapshot, clock=first.clock)
    await ws.runner.recover_all()
    await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert status.state == "accepted"
    [ref] = await ws.vault.list(A)
    assert ref.name == "定稿.md"
    assert (await ws.vault.artifact(A, status.artifact_ids[0])).file_id == ref.id


async def test_restart_discard_failure_leaves_job_for_next_recovery(
        caplog: pytest.LogCaptureFixture) -> None:
    """恢复时丢上次的成果失败：不重排（免得存回旧字节），记日志，派工留在原状态。"""
    hook = _CrashAfterStore()
    first = hooked(hook)
    job = await first.service.dispatch(A, JobSpec("document", "x"))
    await idle(first.runner)
    assert hook.snapshot is not None
    broken = StoreHook(discard_error=RuntimeError("丢弃坏了"))
    ws = make_workshop(executor=ScriptedExecutor(MD), artifacts=broken,  # type: ignore[arg-type]
                       storage=hook.snapshot, clock=first.clock)
    broken.ws = ws
    with caplog.at_level(logging.ERROR):
        await ws.runner.recover_all()
        await idle(ws.runner)
    assert (await ws.job(job)).state == "accepting"
    assert any("这次不重排" in r.getMessage() for r in caplog.records)


async def test_accepted_write_landed_but_errored_keeps_artifacts(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """改 accepted 的写落了库但回执丢了（抛错）：重读看到 accepted，按成功处理，成果不丢。"""
    real = JobDocuments.write

    async def flaky(self: JobDocuments, *args: object, **kw: object) -> object:
        """accepted 那次写落库后抛错。"""
        doc = await real(self, *args, **kw)  # type: ignore[arg-type]
        if args[2].state == "accepted":  # type: ignore[attr-defined]
            raise OSError("提交后连接断了")
        return doc
    monkeypatch.setattr(JobDocuments, "write", flaky)
    ws = make_workshop(executor=ScriptedExecutor(MD))
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert status.state == "accepted"
    [aid] = status.artifact_ids
    art = await ws.vault.artifact(A, aid)
    assert [r.id for r in await ws.vault.list(A)] == [art.file_id]


async def test_accepted_write_errored_and_reread_failed_keeps_artifacts(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """改 accepted 的写落了库但抛错，重读也失败：不知道落没落，不丢成果（留给清扫）。"""
    real_write, real_get = JobDocuments.write, JobDocuments.get
    broken = {"get": False}

    async def flaky_write(self: JobDocuments, *args: object, **kw: object) -> object:
        """accepted 那次写落库后抛错，紧接着的一次重读也坏掉。"""
        doc = await real_write(self, *args, **kw)  # type: ignore[arg-type]
        if args[2].state == "accepted":  # type: ignore[attr-defined]
            broken["get"] = True
            raise OSError("提交后连接断了")
        return doc

    async def flaky_get(self: JobDocuments, *args: object, **kw: object) -> object:
        """坏掉时只坏一次。"""
        if broken["get"]:
            broken["get"] = False
            raise OSError("重读也断了")
        return await real_get(self, *args, **kw)  # type: ignore[arg-type]
    monkeypatch.setattr(JobDocuments, "write", flaky_write)
    monkeypatch.setattr(JobDocuments, "get", flaky_get)
    ws = make_workshop(executor=ScriptedExecutor(MD))
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    with caplog.at_level(logging.ERROR):
        await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert status.state == "accepted"
    [aid] = status.artifact_ids
    art = await ws.vault.artifact(A, aid)
    assert [r.id for r in await ws.vault.list(A)] == [art.file_id]
    assert any("重读派工" in r.getMessage() for r in caplog.records)


async def test_commit_timeout_discards_and_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    """提交段挂住超过时限：按提交失败处理——成果丢掉，派工 failed（internal_error）。"""
    monkeypatch.setattr(execution, "COMMIT_SECONDS", 0.05)
    hook = StoreHook(after=asyncio.Event())  # 存完就挂住
    ws = hooked(hook)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    await idle(ws.runner)
    j = await ws.job(job)
    assert (j.state, j.reason_code) == ("failed", "internal_error")
    assert await ws.vault.list(A) == []


async def test_discard_failure_does_not_mask_original(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """提交段出错、丢弃成果也出错：往外抛的仍是原来的异常，丢弃的错只记日志。"""
    monkeypatch.setattr(execution, "COMMIT_SECONDS", 0.05)
    hook = StoreHook(after=asyncio.Event(), discard_error=RuntimeError("丢弃坏了"))
    ws = hooked(hook)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    with caplog.at_level(logging.ERROR):
        await idle(ws.runner)
    assert (await ws.job(job)).reason_code == "internal_error"
    unexpected = [r for r in caplog.records if "意外错误" in r.getMessage()]
    assert unexpected and unexpected[0].exc_info is not None
    assert isinstance(unexpected[0].exc_info[1], TimeoutError)
    assert any("丢弃派工" in r.getMessage() for r in caplog.records)


async def test_cancel_survives_discard_failure() -> None:
    """取消后的兜底丢弃出错：cancelled 已写下，取消本身不报错。"""
    hook = StoreHook(discard_error=RuntimeError("丢弃坏了"))
    ws = hooked(hook)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    await ws.service.cancel(A, job)
    assert await _state(ws, job) == "cancelled"


async def test_recovery_sweeps_orphan_artifacts_of_cancelled_jobs() -> None:
    """重启清扫：已取消却还留着成果（别的进程造成的孤儿）的，丢掉；accepted 的不动。"""
    ws = make_workshop(executor=ScriptedExecutor(MD))
    done = await ws.service.dispatch(A, JobSpec("document", "x"))
    await idle(ws.runner)
    gone = await ws.service.dispatch(A, JobSpec("document", "y"))
    await ws.service.cancel(A, gone)
    artisan = A.as_actor(Actor("artisan", "document"))
    await ws.vault.store_artifact(artisan, "孤儿.md", md("甲"), "text/markdown",
                                  label=Label(A.compartment, "owner"), job_id=gone,
                                  artisan_id="document", commission_id=None)
    assert len(await ws.vault.list(A)) == 2
    await ws.new_runner().recover_all()
    [left] = await ws.vault.list(A)
    [aid] = (await ws.service.status(A, done)).artifact_ids
    assert (await ws.vault.artifact(A, aid)).file_id == left.id

