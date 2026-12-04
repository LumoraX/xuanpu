"""工坊测试共用的替身与接线：脚本化执行器、固定名册、造整套工坊的 ``make_workshop``。"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from server.contexts.vault import events as _vault_events  # noqa: F401 —— 登记事件类型
from server.contexts.vault.application.service import VaultService
from server.contexts.workshop import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.workshop.api import ArtisanInfo, JobId
from server.contexts.workshop.application.ports import RunRequest, RunResult
from server.contexts.workshop.application.runner import JobRunner
from server.contexts.workshop.application.service import WorkshopService
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Sequence

    from server.contexts.vault.api import ArtifactInfo, VaultArtifacts
    from server.contexts.workshop.domain.job import Job
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16

DOCUMENT = ArtisanInfo("document", "文档", "写文档", ("text", "docx", "pdf", "md"),
                       ("docx", "md"), "1")
SHEET = ArtisanInfo("sheet", "表格与图表", "做表画图", ("text", "csv", "xlsx"),
                    ("xlsx", "png"), "1")
REPORT = ArtisanInfo("report", "报告", "汇总成报告", ("text", "png", "xlsx", "docx"),
                     ("docx", "html", "md"), "1")
ARTISANS = (DOCUMENT, SHEET, REPORT)


def md(*sections: str) -> bytes:
    """现造 markdown：每个章节一个标题。"""
    return "\n".join(f"# {s}\n正文" for s in sections).encode() or b"# x\n"


def deliver(*files: tuple[str, str, bytes]) -> RunResult:
    """按 (文件名, 种类, 内容) 造一份交付：清单与文件都在。"""
    paths = [f"outputs/file{i}.{k}" for i, (_, k, _) in enumerate(files)]  # 路径只许 ASCII
    entries = [{"path": p, "name": n, "kind": k} for p, (n, k, _) in zip(paths, files, strict=True)]
    manifest = json.dumps({"artifacts": entries}).encode()
    return RunResult(manifest, {p: d for p, (_, _, d) in zip(paths, files, strict=True)}, None)


def blocked(needs: str) -> RunResult:
    """卡住：要主人补东西。"""
    return RunResult(None, {}, needs)


@dataclass
class Step:
    """脚本里的一步：先等 ``wait``（若有），再抛 ``raises`` 或交回 ``result``。"""

    result: RunResult | None = None
    raises: BaseException | None = None
    wait: asyncio.Event | None = None


class ScriptedExecutor:
    """脚本化执行器：按 ``job_id`` 或按顺序回放，记下每次请求、谁在跑、谁被取消。"""

    def __init__(self, default: RunResult | None = None) -> None:
        """``default`` 是脚本用完后的交付；没有就报错。"""
        self.default = default
        self.by_job: dict[str, list[Step]] = {}
        self.queue: list[Step] = []
        self.requests: list[RunRequest] = []
        self.running: set[str] = set()
        self.cancelled: list[str] = []

    def script(self, job_id: str, *steps: Step | RunResult) -> None:
        """给某件派工排好几步。"""
        self.by_job.setdefault(job_id, []).extend(_step(s) for s in steps)

    def then(self, *steps: Step | RunResult) -> None:
        """按顺序排几步（不分派工）。"""
        self.queue.extend(_step(s) for s in steps)

    def _next(self, job_id: str) -> Step:
        """取下一步。"""
        if self.by_job.get(job_id):
            return self.by_job[job_id].pop(0)
        if self.queue:
            return self.queue.pop(0)
        if self.default is None:
            raise AssertionError(f"派工 {job_id} 没有脚本")
        return Step(self.default)

    def requests_of(self, job_id: str) -> list[RunRequest]:
        """某件派工收到的全部请求。"""
        return [r for r in self.requests if r.job_id == job_id]

    async def run(self, request: RunRequest) -> RunResult:
        """回放一步。"""
        self.requests.append(request)
        step = self._next(request.job_id)
        self.running.add(request.job_id)
        try:
            if step.wait is not None:
                await step.wait.wait()
            if step.raises is not None:
                raise step.raises
            assert step.result is not None
            return step.result
        except asyncio.CancelledError:
            self.cancelled.append(request.job_id)
            raise
        finally:
            self.running.discard(request.job_id)


def _step(s: Step | RunResult) -> Step:
    """``RunResult`` 包成一步。"""
    return s if isinstance(s, Step) else Step(s)


class StaticRoster:
    """固定名册。"""

    def __init__(self, artisans: Sequence[ArtisanInfo]) -> None:
        """记下匠人。"""
        self._artisans = list(artisans)

    def artisans(self) -> list[ArtisanInfo]:
        """全部匠人。"""
        return list(self._artisans)


class TickClock:
    """每读一次走 1 毫秒的时钟，保证先派的 ``created_at`` 更早。"""

    def __init__(self, start: datetime = T0) -> None:
        """起点。"""
        self._now = start

    def __call__(self) -> datetime:
        """读时间。"""
        self._now += timedelta(milliseconds=1)
        return self._now


@dataclass
class Workshop:
    """一整套工坊：存储、资料库、执行器、调度器与服务。"""

    storage: MemoryStorage
    vault: VaultService
    issuer: FakeScopeIssuer
    executor: ScriptedExecutor
    runner: JobRunner
    service: WorkshopService
    clock: TickClock
    limits: dict[str, Any] = field(default_factory=dict)
    roster: StaticRoster | None = None

    def new_runner(self, executor: ScriptedExecutor | None = None,
                   artifacts: VaultArtifacts | None = None) -> JobRunner:
        """同一存储上再造一个调度器（模拟重启），可换执行器与成果入口。"""
        return JobRunner(self.storage, self.issuer, self.vault, artifacts or self.vault,
                         executor or self.executor, self.clock, **self.limits,
                         roster=self.roster)

    def other_process(self) -> WorkshopService:
        """同一存储上另一个进程里的工坊服务（自己的调度器，不共享进程内的锁与任务）。"""
        return WorkshopService(self.storage, self.vault, self.vault,
                               StaticRoster(ARTISANS), self.new_runner(), self.clock)

    async def job(self, job_id: JobId, scope: Scope = A) -> Job:
        """读派工。"""
        jobs = await self.service.jobs(scope)
        return next(j for j in jobs if j.id == job_id)

    async def event_types(self, scope: Scope = A) -> list[str]:
        """这位主人的全部事件类型，按顺序。"""
        return [e.type for e in await self.storage.read(scope)]


def make_workshop(artisans: Sequence[ArtisanInfo] = ARTISANS,
                  executor: ScriptedExecutor | None = None, *, max_parallel: int = 3,
                  max_seconds: float = 5.0, max_bytes: int = 1_000_000,
                  artifacts: VaultArtifacts | None = None,
                  storage: MemoryStorage | None = None,
                  clock: TickClock | None = None, research: bool = False) -> Workshop:
    """造整套工坊；``artifacts`` 只替换调度器用的成果入口（插钩子用）；可接在已有存储上。

    ``research`` 是 ``v2.research`` 段是否生效（第 3 波 N7：联网工具与会诊）。
    """
    clock = clock or TickClock()
    storage = storage or MemoryStorage(clock=clock)
    vault = VaultService(storage, clock=clock)
    issuer = FakeScopeIssuer()
    executor = executor or ScriptedExecutor()
    limits: dict[str, Any] = {"max_parallel": max_parallel, "max_seconds": max_seconds,
                              "max_bytes": max_bytes}
    roster = StaticRoster(artisans)
    runner = JobRunner(storage, issuer, vault, artifacts or vault, executor, clock, **limits,
                       roster=roster)
    service = WorkshopService(storage, vault, vault, roster, runner, clock, research=research)
    return Workshop(storage, vault, issuer, executor, runner, service, clock, limits, roster)


class StoreHook:
    """成果入口的钩子：存之前等 ``before``（若给），存完发 ``stored``，再等 ``after``（若给）。"""

    def __init__(self, before: asyncio.Event | None = None,
                 after: asyncio.Event | None = None,
                 discard_error: Exception | None = None) -> None:
        """工坊造好后再填 ``ws``；给了 ``discard_error`` 时丢弃成果就抛它。"""
        self.ws: Workshop | None = None
        self.before, self.after = before, after
        self.discard_error = discard_error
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

    async def discard_job_artifacts(self, scope: Scope, job_id: str) -> int:
        """按设好的出错或交给真资料库。"""
        assert self.ws is not None
        if self.discard_error is not None:
            raise self.discard_error
        return await self.ws.vault.discard_job_artifacts(scope, job_id)

    def __getattr__(self, name: str) -> object:
        """其余方法转给真资料库。"""
        assert self.ws is not None
        return getattr(self.ws.vault, name)


def hooked(hook: StoreHook, result: RunResult | None = None) -> Workshop:
    """调度器用钩子存成果的工坊；执行器总交 ``result``（缺省一份 md）。"""
    result = result or deliver(("周报.md", "md", md("摘要", "进展")))
    ws = make_workshop(executor=ScriptedExecutor(result), artifacts=hook)  # type: ignore[arg-type]
    hook.ws = ws
    return ws




def crash_copy(ws: Workshop) -> MemoryStorage:
    """此刻已提交数据的副本：模拟进程在这一刻被杀，重启后看到的就是它。

    提交段不受任务取消打断，所以「死在提交段中间」没法靠取消任务模拟，只能这样拍快照。
    （读了内存存储的内部字段，仅测试用。）
    """
    copy_ = MemoryStorage(clock=ws.clock)
    copy_.state = copy.deepcopy(ws.storage.state)
    copy_._blob_impl._blobs = copy.deepcopy(ws.storage._blob_impl._blobs)
    copy_.documents = type(ws.storage.documents)(copy_.state)  # type: ignore[call-arg]
    return copy_


@contextlib.asynccontextmanager
async def serving(runner: JobRunner) -> AsyncIterator[asyncio.Task[None]]:
    """在后台跑 ``serve()``；退出时取消它并等它收尾。"""
    task = asyncio.create_task(runner.serve())
    await asyncio.sleep(0)
    try:
        yield task
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)


async def idle(runner: JobRunner, scope: Scope = A, timeout: float = 5.0) -> None:
    """``run_until_idle`` 加超时：出了回归也不会把 CI 挂住。"""
    await asyncio.wait_for(runner.run_until_idle(scope.owner_id), timeout=timeout)


async def until(check: Callable[[], Awaitable[bool]], timeout: float = 2.0) -> None:
    """轮询直到 ``check`` 为真；超时抛 ``TimeoutError``，测试不会挂住。"""
    async def loop() -> None:
        """一直查到为真。"""
        while not await check():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(loop(), timeout=timeout)
