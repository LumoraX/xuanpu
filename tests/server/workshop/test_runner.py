"""调度器的测试：单派、并行上限、接力、验收重做、卡住、机密、超时、取消与重启续跑。"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

import pytest

from server.contexts.workshop.api import JobId, JobSpec
from server.kernel.errors import ConflictError, RuntimeUnavailableError
from server.kernel.models.ports import ModelProviderUnavailable
from server.kernel.scope import Label
from tests.server.workshop.support import (
    PNG,
    A,
    ScriptedExecutor,
    Step,
    blocked,
    crash_copy,
    deliver,
    idle,
    make_workshop,
    md,
    serving,
    until,
)

if TYPE_CHECKING:
    from server.contexts.vault.api import ArtifactInfo
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.workshop.support import Workshop

MD = deliver(("周报.md", "md", md("摘要", "进展")))


async def _state(ws: Workshop, job: JobId) -> str:
    """派工当前状态。"""
    return (await ws.service.status(A, job)).state


async def test_single_job_events_in_order() -> None:
    """派 → 跑完 → accepted；事件依次 JobStarted、FileVersioned、JobAccepted，同一委托号。"""
    ws = make_workshop(executor=ScriptedExecutor(MD))
    job = await ws.service.dispatch(A, JobSpec("document", "写周报", commission_id="com_1",
                                               expected=("md",), required_sections=("摘要",)))
    await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert (status.state, status.attempt) == ("accepted", 1)
    evs = await ws.storage.read(A)
    assert [e.type for e in evs] == ["workshop.JobStarted", "vault.FileVersioned",
                                     "workshop.JobAccepted"]
    assert {e.commission_id for e in evs} == {"com_1"}
    assert all(e.actor.kind == "artisan" and e.actor.id == "document" for e in evs)
    assert evs[0].payload == {"job_id": job, "artisan_id": "document", "relay_from": [],
                              "attempt": 1}
    assert evs[2].payload["artifact_ids"] == list(status.artifact_ids)
    [aid] = status.artifact_ids
    art = await ws.vault.artifact(A, aid)
    assert (art.job_id, art.commission_id, art.artisan_id, art.name) == (
        job, "com_1", "document", "周报.md")
    assert (await ws.vault.get(A, art.file_id)).data == md("摘要", "进展")
    [req] = ws.executor.requests
    assert req.scope.actor.kind == "artisan" and req.feedback is None


async def test_rejected_once_then_redo_passes() -> None:
    """第一次缺章节被拒，带意见重做；第二次通过，attempt 为 2。"""
    ex = ScriptedExecutor()
    ex.then(deliver(("周报.md", "md", md("进展"))), MD)
    ws = make_workshop(executor=ex)
    job = await ws.service.dispatch(A, JobSpec("document", "写周报", expected=("md",),
                                               required_sections=("摘要",)))
    await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert (status.state, status.attempt) == ("accepted", 2)
    second = ex.requests[1]
    assert second.attempt == 2 and second.feedback is not None and "摘要" in second.feedback
    assert await ws.event_types() == ["workshop.JobStarted", "workshop.JobStarted",
                                      "vault.FileVersioned", "workshop.JobAccepted"]


async def test_rejected_twice_fails_no_artifacts() -> None:
    """两次都漏交 png：failed（acceptance_failed），资料库里什么都没有。"""
    ws = make_workshop(executor=ScriptedExecutor(deliver(("表.png", "png", b"not a png"))))
    job = await ws.service.dispatch(A, JobSpec("sheet", "画图", expected=("xlsx", "png")))
    await idle(ws.runner)
    j = await ws.job(job)
    assert (j.state, j.reason_code) == ("failed", "acceptance_failed")
    assert await ws.vault.list(A) == []
    [failed] = await ws.storage.read(A, types={"workshop.JobFailed"})
    assert failed.payload["alternatives"] and failed.actor.kind == "artisan"
    second = ws.executor.requests[1]
    assert second.feedback is not None and "xlsx" in second.feedback


async def test_parallel_limit_three() -> None:
    """4 件独立派工：3 件 running、第 4 件 queued；放行一件后第 4 件开始。"""
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    gates = [asyncio.Event() for _ in range(4)]
    jobs = []
    for i in range(4):
        jobs.append(await ws.service.dispatch(A, JobSpec("document", f"活 {i}")))
        ex.script(jobs[-1], Step(deliver((f"{i}.md", "md", md("甲"))), wait=gates[i]))
    async with serving(ws.runner):
        async def three_running() -> bool:
            """三件在跑。"""
            return len(ex.running) == 3
        await until(three_running)
        assert [await _state(ws, j) for j in jobs] == ["running"] * 3 + ["queued"]
        gates[0].set()

        async def fourth_running() -> bool:

            """第四件开跑了。"""
            return jobs[3] in ex.running
        await until(fourth_running)
        assert await _state(ws, jobs[0]) == "accepted"
        for g in gates[1:]:
            g.set()

        async def all_done() -> bool:

            """四件都 accepted。"""
            return [await _state(ws, j) for j in jobs] == ["accepted"] * 4
        await until(all_done)


async def test_relay_passes_upstream_png() -> None:
    """上游 sheet 交 png → 下游 report 的输入里有它，relay_from 是上游 id。"""
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    up = await ws.service.dispatch(A, JobSpec("sheet", "画图", expected=("png",)))
    down = await ws.service.dispatch(A, JobSpec("report", "汇总", relay_from=(up,),
                                                expected=("html",)))
    ex.script(up, deliver(("chart.png", "png", PNG)))
    ex.script(down, deliver(("报告.html", "html", b"<h1>summary</h1>")))
    await idle(ws.runner)
    assert [await _state(ws, j) for j in (up, down)] == ["accepted", "accepted"]
    [req] = ex.requests_of(down)
    [inp] = req.inputs
    assert (inp.name, inp.content_type, inp.data, inp.relay_from) == (
        "chart.png", "image/png", PNG, up)
    [started] = [e for e in await ws.storage.read(A, types={"workshop.JobStarted"})
                 if e.payload["job_id"] == down]
    assert started.payload["relay_from"] == [up]


async def test_upstream_failed_fails_downstream_naming_it() -> None:
    """上游执行器出错 failed → 下游 failed（upstream_failed），第一条替代办法指名上游。"""
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    up = await ws.service.dispatch(A, JobSpec("sheet", "画图"))
    down = await ws.service.dispatch(A, JobSpec("report", "汇总", relay_from=(up,)))
    ex.script(up, Step(raises=RuntimeError("炸了")))
    await idle(ws.runner)
    assert (await ws.job(up)).reason_code == "executor_error"
    assert (await ws.job(down)).reason_code == "upstream_failed"
    assert ex.requests_of(down) == []
    fails = {e.payload["job_id"]: e for e in await ws.storage.read(
        A, types={"workshop.JobFailed"})}
    first = fails[down].payload["alternatives"][0]
    assert "sheet" in first and up in first
    assert fails[down].actor.kind == "system"


async def test_cancelled_upstream_fails_downstream() -> None:
    """上游被取消，下游在下一次调度里 failed。"""
    ws = make_workshop(executor=ScriptedExecutor(MD))
    up = await ws.service.dispatch(A, JobSpec("sheet", "画图"))
    down = await ws.service.dispatch(A, JobSpec("report", "汇总", relay_from=(up,)))
    await ws.service.cancel(A, up)
    await idle(ws.runner)
    assert (await ws.job(down)).reason_code == "upstream_failed"


async def test_blocked_emits_needs() -> None:
    """匠人说缺东西：blocked，blocker 是那句话，JobBlocked 由匠人发。"""
    ws = make_workshop(executor=ScriptedExecutor(blocked("请提供上季度销售表")))
    job = await ws.service.dispatch(A, JobSpec("sheet", "做表", commission_id="com_2"))
    await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert (status.state, status.blocker) == ("blocked", "请提供上季度销售表")
    [ev] = await ws.storage.read(A, types={"workshop.JobBlocked"})
    assert ev.payload["needs"] == "请提供上季度销售表" and ev.actor.kind == "artisan"
    assert ev.commission_id == "com_2"


async def test_secret_input_fails_without_running(monkeypatch: pytest.MonkeyPatch) -> None:
    """输入里有机密文件：直接 failed（secret_input），执行器一次没被调，内容一个字节没读。"""
    ws = make_workshop(executor=ScriptedExecutor(MD))
    ref = await ws.vault.store(A, "密.md", md("甲"), "text/markdown",
                               label=Label(A.compartment, "owner", "secret"))
    job = await ws.service.dispatch(A, JobSpec("document", "x", inputs=(ref.id,)))

    async def no_read(*args: object, **kw: object) -> None:
        """机密输入不该被读出内容。"""
        raise AssertionError("读了机密文件的内容")
    monkeypatch.setattr(ws.vault, "get", no_read)
    await idle(ws.runner)
    assert (await ws.job(job)).reason_code == "secret_input"
    assert ws.executor.requests == []
    [ev] = await ws.storage.read(A, types={"workshop.JobFailed"})
    assert len(ev.payload["alternatives"]) == 2
    assert await ws.event_types() == ["vault.FileVersioned", "workshop.JobFailed"]


async def test_input_file_passed_with_label() -> None:
    """主人的文件作为输入交下去，带标签；成果标签取输入最严的。"""
    ws = make_workshop(executor=ScriptedExecutor(MD))
    label = Label(A.compartment, "external", "private")
    ref = await ws.vault.store(A, "材料.md", md("甲"), "text/markdown", label=label)
    job = await ws.service.dispatch(A, JobSpec("document", "x", inputs=(ref.id,)))
    await idle(ws.runner)
    [req] = ws.executor.requests
    assert [(i.name, i.relay_from) for i in req.inputs] == [("材料.md", None)]
    assert req.input_labels == (label,)
    [aid] = (await ws.service.status(A, job)).artifact_ids
    art = await ws.vault.artifact(A, aid)
    assert (await ws.vault.info(A, art.file_id)).label == label


async def test_timeout_fails() -> None:
    """执行器挂住：超时 failed（timeout），执行器被取消。"""
    ws = make_workshop(executor=ScriptedExecutor(), max_seconds=0.05)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    ws.executor.script(job, Step(wait=asyncio.Event()))
    await idle(ws.runner)
    assert (await ws.job(job)).reason_code == "timeout"
    assert ws.executor.cancelled == [job]


async def test_model_and_sandbox_errors_map_to_reason_codes() -> None:
    """模型不可用、沙盒不可用各有原因码，替代办法非空。"""
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    m = await ws.service.dispatch(A, JobSpec("document", "x"))
    s = await ws.service.dispatch(A, JobSpec("document", "y"))
    ex.script(m, Step(raises=ModelProviderUnavailable("挂了")))
    ex.script(s, Step(raises=RuntimeUnavailableError("没沙盒")))
    await idle(ws.runner)
    assert (await ws.job(m)).reason_code == "model_unavailable"
    assert (await ws.job(s)).reason_code == "sandbox_unavailable"
    for ev in await ws.storage.read(A, types={"workshop.JobFailed"}):
        assert ev.payload["alternatives"]


async def test_cancel_running_closes_task() -> None:
    """在跑时取消：执行器被取消，状态 cancelled，发 JobCancelled。"""
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    ex.script(job, Step(wait=asyncio.Event()))
    async with serving(ws.runner):
        async def running() -> bool:
            """这件活在跑。"""
            return job in ex.running
        await until(running)
        await asyncio.wait_for(ws.service.cancel(A, job), timeout=2)
        assert ex.cancelled == [job]
        assert await _state(ws, job) == "cancelled"
    assert await ws.event_types() == ["workshop.JobStarted", "workshop.JobCancelled"]


class _StoreHook:
    """成果入口的钩子：存之前等 ``before``（若给），存完发 ``stored``，再等 ``after``（若给）。"""

    def __init__(self, before: asyncio.Event | None = None,
                 after: asyncio.Event | None = None) -> None:
        """工坊造好后再填 ``ws``。"""
        self.ws: Workshop | None = None
        self.before, self.after = before, after
        self.entered = asyncio.Event()
        self.stored = asyncio.Event()

    async def store_artifact(self, *args: object, **kw: object) -> ArtifactInfo:
        """按设好的节奏交给真资料库。"""
        assert self.ws is not None
        self.entered.set()
        if self.before is not None:
            await self.before.wait()
        info = await self.ws.vault.store_artifact(*args, **kw)  # type: ignore[arg-type]
        self.stored.set()  # 已提交
        await (self.after.wait() if self.after is not None else asyncio.sleep(0.01))
        return info

    def __getattr__(self, name: str) -> object:
        """其余方法转给真资料库。"""
        assert self.ws is not None
        return getattr(self.ws.vault, name)


def _hooked(hook: _StoreHook) -> Workshop:
    """调度器用钩子存成果的工坊。"""
    ws = make_workshop(executor=ScriptedExecutor(MD), artifacts=hook)  # type: ignore[arg-type]
    hook.ws = ws
    return ws


async def test_cancel_from_other_task_after_store_waits_for_commit() -> None:
    """同进程：成果已存、还没改 accepted 时另一个任务来取消——取消等提交段做完，看到 accepted 抛冲突。"""
    hook = _StoreHook()
    ws = _hooked(hook)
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
    hook = _StoreHook(before=gate) if when == "before_store" else _StoreHook(after=gate)
    ws = _hooked(hook)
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


async def test_restart_requeues_with_attempt_2() -> None:
    """第一个调度器在 running 时死掉；新调度器 recover_all 后跑完，attempt 为 2。"""
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    ex.script(job, Step(wait=asyncio.Event()))
    async with serving(ws.runner):
        async def running() -> bool:
            """这件活在跑。"""
            return job in ex.running
        await until(running)
    assert await _state(ws, job) == "running"  # 死了：文档没动
    second = ws.new_runner(executor=ScriptedExecutor(MD))
    await second.recover_all()
    assert (await ws.service.status(A, job)).state == "queued"
    await idle(second)
    status = await ws.service.status(A, job)
    assert (status.state, status.attempt) == ("accepted", 2)


async def test_shutdown_during_commit_finishes_commit() -> None:
    """提交段里工作者被停：提交段照样做完（accepted、成果在），再把取消往外抛。"""
    gate = asyncio.Event()
    hook = _StoreHook(after=gate)
    ws = _hooked(hook)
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


class _CrashAfterStore(_StoreHook):
    """存完成果就给存储拍快照：那一刻进程「死了」。"""

    snapshot: MemoryStorage | None = None

    async def store_artifact(self, *args: object, **kw: object) -> ArtifactInfo:
        """存完拍快照，之后照常（快照之后的事对重启后的进程不存在）。"""
        assert self.ws is not None
        info = await self.ws.vault.store_artifact(*args, **kw)  # type: ignore[arg-type]
        self.snapshot = crash_copy(self.ws)
        return info


async def test_restart_after_artifacts_stored_no_duplicate_versions() -> None:
    """存完成果、改 accepted 前死掉；重启跑完后成果不重复、版本只有 1。"""
    hook = _CrashAfterStore()
    first = _hooked(hook)
    job = await first.service.dispatch(A, JobSpec("document", "x"))
    await idle(first.runner)
    assert hook.snapshot is not None
    ws = make_workshop(executor=ScriptedExecutor(MD), storage=hook.snapshot, clock=first.clock)
    assert await _state(ws, job) == "accepting"
    await ws.runner.recover_all()
    await idle(ws.runner)
    status = await ws.service.status(A, job)
    assert (status.state, status.attempt) == ("accepted", 2)
    [ref] = await ws.vault.list(A)
    assert ref.version == 1
    assert (await ws.vault.artifact(A, status.artifact_ids[0])).file_id == ref.id


async def test_recover_skips_inactive_owner() -> None:
    """不活跃的主人在恢复时跳过，不影响别人。"""
    ex = ScriptedExecutor()
    ws = make_workshop(executor=ex)
    job = await ws.service.dispatch(A, JobSpec("document", "x"))
    ex.script(job, Step(wait=asyncio.Event()))
    async with serving(ws.runner):
        async def running() -> bool:
            """这件活在跑。"""
            return job in ex.running
        await until(running)
    ws.issuer.inactive.add(A.owner_id)
    await ws.new_runner().recover_all()
    assert await _state(ws, job) == "running"


class _BrokenInfo:
    """成果入口的钩子：在派工开跑之后查文件概况时出意外错误（模拟存储坏了）。"""

    def __init__(self) -> None:
        """工坊造好后再填进来。"""
        self.ws: Workshop | None = None
        self.calls = 0

    async def info(self, *args: object, **kw: object) -> object:
        """出错。"""
        self.calls += 1
        raise RuntimeError("存储坏了")

    def __getattr__(self, name: str) -> object:
        """其余方法转给真资料库。"""
        assert self.ws is not None
        return getattr(self.ws.vault, name)


async def test_unexpected_error_fails_internal_without_looping() -> None:
    """执行中出意外：写成 failed（internal_error），不被反复调度。"""
    hook = _BrokenInfo()
    ws = make_workshop(executor=ScriptedExecutor(MD), artifacts=hook)  # type: ignore[arg-type]
    hook.ws = ws
    ref = await ws.vault.store(A, "a.md", md("甲"), "text/markdown",
                               label=Label(A.compartment, "owner"))
    job = await ws.service.dispatch(A, JobSpec("document", "x", inputs=(ref.id,)))
    await idle(ws.runner)
    j = await ws.job(job)
    assert (j.state, j.reason_code) == ("failed", "internal_error")
    assert hook.calls == 1 and ws.executor.requests == []
