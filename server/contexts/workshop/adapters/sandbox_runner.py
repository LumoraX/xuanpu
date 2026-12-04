"""沙盒执行器：在一个派工一个的沙盒里让匠人把活干一遍（红线 1、3）。

与旧 ``TaskRunner`` 同序：输入 → 沙盒 → 执行 → 冻结 → 导出 → 收拾。

- 工作区 ``<workspace_root>/<owner_id>/<job_id>-<attempt>/ws``，同名旧目录先删；引擎的会话记录放在
  同级 ``threads/``（工作区外，沙盒里看不到）。
- 输入：本机后端没有只读挂载，把输入写进 ``ws/inputs/``（上游成果在 ``inputs/relay/<上游 id>/``，
  ``relay`` 这个名字留给上游文件夹，主人的同名文件改名），
  文件 ``0o444``、目录 ``0o555``；Docker 后端写进同级 ``in/``，作为 ``input_root`` 只读挂载。
- 智能体回路是进程内的 taifeng 引擎（一方代码）；技能脚本与命令只经沙盒的执行器在沙盒进程里跑，
  匠人包里的任何代码都不 import 进服务进程。引擎没有进程内的文件工具，读写工作区只经沙盒进程
  （防沙盒进程用符号链接竞态让服务进程读写工作区外）；``read_skill`` 只读包目录，沙盒对它只读。模型调用经 ``GatewayModelClient`` 转给网关。
- 「冻结」用最强的办法：先关引擎池，再关沙盒（强杀全部进程 / 销毁容器），之后才从宿主读成果，
  所以导出时没有任何写入者。导出用 ``taifeng_sandbox.export_files``，不跟随符号链接，总量受
  ``max_output_bytes`` 限制。
- 无论成败、被取消，引擎池、沙盒、工作区都会收拾掉；收拾本身不被再次取消打断。
- 删工作区全程不跟随符号链接（``_remove_tree``）：本机后端收不掉脱离进程组的子进程，它们可能在
  收拾时把目录换成指向宿主的链接。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import stat
import unicodedata
from collections.abc import AsyncGenerator
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import taifeng
from pydantic import ValidationError
from taifeng_sandbox import export_files, python_script_executor, shell_script_executor

from server.contexts.workshop.adapters.model_client import GatewayModelClient
from server.contexts.workshop.application.ports import RunResult
from server.contexts.workshop.domain.kinds import KIND_CONTENT_TYPES, DeliveryManifest
from server.kernel.errors import RuntimeCleanupRequiredError
from server.kernel.models.ports import SecretInputRefused
from server.kernel.runtime.sandbox import DockerSandboxProvider

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from pathlib import Path

    from server.contexts.workshop.adapters.roster import PackageRoster
    from server.contexts.workshop.adapters.web_tools import ArtisanWebTools, WebToolsFactory
    from server.contexts.workshop.application.ports import JobInput, RunRequest
    from server.kernel.models.ports import ModelGateway
    from server.kernel.plugins.packages import ResolvedPackage
    from server.kernel.runtime.sandbox import SandboxHandle, SandboxProvider

__all__ = ["ArtisanTurnError", "SandboxJobExecutor"]

logger = logging.getLogger(__name__)

MANIFEST_PATH = "outputs/manifest.json"
BLOCKED_PATH = "outputs/blocked.json"
RELAY_DIR = "relay"
"""``inputs/`` 下留给上游成果的文件夹名；主人的文件不会占用它。"""
_MANIFEST_MAX_BYTES = 65536
_BLOCKED_MAX_BYTES = 8192
_NEEDS_MAX_CHARS = 500
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
_KIND_OF = {content_type: kind for kind, content_type in KIND_CONTENT_TYPES.items()}


class ArtisanTurnError(RuntimeError):
    """匠人这一轮没有正常结束（失败、挂起或引擎关停），且不是模型网关的错误。"""


class SandboxJobExecutor:
    """实现 ``JobExecutor``：一个派工一个沙盒、一个工作区，彼此看不到。"""

    def __init__(self, sandboxes: SandboxProvider, roster: PackageRoster, gateway: ModelGateway,
                 *, workspace_root: Path, python: str, extra_readable_roots: tuple[Path, ...],
                 max_output_bytes: int, web_tools: WebToolsFactory | None = None) -> None:
        """依赖与配置都经构造函数注入。

        Args:
            sandboxes: 沙盒供给方（本机或 Docker）。
            roster: 匠人名册，给出可运行的包与入口技能。
            gateway: 模型网关。
            workspace_root: 各派工工作区的根目录。
            python: 沙盒里跑技能脚本的解释器。
            extra_readable_roots: 沙盒里额外可读的目录（通常是解释器与依赖所在处）。
            max_output_bytes: 一次交付（清单 + 全部成果）的总字节上限。
            web_tools: 匠人联网代理（第 3 波 N7，``v2.research`` 生效时才有）；派工带 ``tools`` 时
                按它造这一次尝试的 ``web_search``/``web_read``。
        """
        if max_output_bytes < 1:
            raise ValueError("max_output_bytes 要是正数")
        self._sandboxes = sandboxes
        self._roster = roster
        self._gateway = gateway
        self._root = workspace_root
        self._python = python
        self._extra = extra_readable_roots
        self._max_bytes = max_output_bytes
        self._web_tools = web_tools

    async def run(self, request: RunRequest) -> RunResult:
        """干一遍；被取消时关掉引擎池与沙盒、删掉工作区，再把取消往外抛。

        Raises:
            SecretInputRefused: 输入里有 secret 标签（不开沙盒、不调模型）。
            RuntimeUnavailableError: 沙盒后端不可用（调度器记 ``sandbox_unavailable``）。
            ModelError: 模型网关出错（调度器记 ``model_unavailable``）。
        """
        if any(label.sensitivity == "secret" for label in request.input_labels):
            raise SecretInputRefused("这件派工用到了标为 secret 的数据，不能交给匠人")
        package = self._roster.package(request.artisan_id)
        job_dir = self._job_dir(request)
        await self._sandboxes.close_workspace(job_dir / "ws")
        await asyncio.to_thread(_remove_tree, job_dir)
        return await _guarded(self._attempt(package, request, job_dir),
                              lambda: asyncio.to_thread(_remove_tree, job_dir), "删工作区")

    def _job_dir(self, request: RunRequest) -> Path:
        """这一次尝试的目录；主人与派工 id 必须是安全的路径段。"""
        owner, job = str(request.scope.owner_id), str(request.job_id)
        if not (_SEGMENT.fullmatch(owner) and _SEGMENT.fullmatch(job)):
            raise ValueError(f"主人或派工 id 不能当目录名：{owner!r} / {job!r}")
        return self._root / owner / f"{job}-{request.attempt}"

    async def _attempt(self, package: ResolvedPackage, request: RunRequest,
                       job_dir: Path) -> RunResult:
        """放好输入、开沙盒、跑引擎、关沙盒，最后从宿主读成果。"""
        workspace = job_dir / "ws"
        docker = isinstance(self._sandboxes, DockerSandboxProvider)
        input_root = job_dir / "in" if docker else workspace / "inputs"
        listing = await asyncio.to_thread(_stage_inputs, input_root, request.inputs)
        tools = self._tools_for(request)
        handle = await self._open(package, workspace, input_root if docker else None)
        await _guarded(self._drive(package, handle, request, job_dir, listing, tools),
                       handle.close, "关沙盒")
        result = await self._collect(workspace)
        if tools is None:
            return result
        return replace(result, sources=tools.sources(), touched_external=tools.touched_external)

    def _tools_for(self, request: RunRequest) -> ArtisanWebTools | None:
        """这一次尝试的联网工具；派工不带 ``tools`` 就没有。

        派工带着 ``tools`` 而联网代理没接（段在派工之后被关了）：不给工具、记 WARNING，匠人照技能约定
        写「没法到外面查」的卡点。
        """
        if not request.tools:
            return None
        if self._web_tools is None:
            logger.warning("派工 %s 带联网工具，但联网代理没有接上（v2.research 没生效），不给工具",
                           request.job_id)
            return None
        return self._web_tools.for_request(request)

    async def _open(self, package: ResolvedPackage, workspace: Path,
                    input_root: Path | None) -> SandboxHandle:
        """开沙盒；启动失败但留有资源时先回收再抛。"""
        try:
            return await self._sandboxes.open(package, workspace, input_root=input_root,
                                              extra_readable_roots=self._extra)
        except RuntimeCleanupRequiredError as exc:
            try:
                await exc.cleanup()
            except Exception:
                logger.exception("沙盒启动失败后的回收也失败了：%s", workspace)
            raise

    async def _drive(self, package: ResolvedPackage, handle: SandboxHandle, request: RunRequest,
                     job_dir: Path, listing: list[tuple[str, str]],
                     web: ArtisanWebTools | None) -> None:
        """建引擎池、提交一条要求、等这一轮结束；引擎池无论如何都会关掉。"""
        client = GatewayModelClient(self._gateway, request.scope,
                                    tier=package.manifest.spec.model.tier,
                                    commission_id=request.commission_id,
                                    input_labels=request.input_labels)
        threads = job_dir / "threads"
        await asyncio.to_thread(threads.mkdir, parents=True, exist_ok=True)
        pool = await self._pool(package, handle, client, threads,
                                web.specs() if web is not None else [])
        await _guarded(self._turn(pool, request, handle, listing, client), pool.close, "关引擎池")

    async def _pool(self, package: ResolvedPackage, handle: SandboxHandle,
                    client: GatewayModelClient, threads: Path,
                    web: list[taifeng.ToolSpec]) -> taifeng.EnginePool:
        """按包清单建引擎池：脚本与命令都经沙盒的执行器跑，没有进程内的文件工具。

        ``web`` 是经内核代理的联网工具（处理函数在内核进程里，不进沙盒；第 3 波 N7）。
        """
        spec = package.manifest.spec
        env = handle.process_env()
        policy = taifeng.PermissionPolicy(default_mode="allow")
        return await taifeng.EnginePool.create(
            skills_dir=package.skills_dir, threads_dir=threads, model_client=client,
            script_executors={
                "python": python_script_executor(handle.executor, python=self._python, env=env),
                "shell": shell_script_executor(handle.executor, env=env)},
            extra_tools=[*_tools(handle, policy, shell=spec.policy.sandbox.shell), *web],
            permission_policy=policy, compressors=[], auto_retry=False,
            max_iterations=spec.policy.budget.max_iterations,
            max_session_tokens=spec.policy.budget.max_session_tokens)

    async def _turn(self, pool: taifeng.EnginePool, request: RunRequest, handle: SandboxHandle,
                    listing: list[tuple[str, str]], client: GatewayModelClient) -> None:
        """提交要求并等根轮结束；失败时优先交回模型网关的原错误。"""
        engine = await pool.get_or_create(session_id=f"{request.job_id}:{request.attempt}",
                                          entry_skill_id=self._roster.entry_skill(request.artisan_id))
        text = brief_text(request, listing, handle.workspace_inside)
        ending, detail = await _root_ending(engine, taifeng.UserMessage(text=text))
        if ending == "turn_completed" and detail.get("success") is True:
            return
        if client.failures:
            raise client.failures[-1]
        reason = detail.get("error") or detail.get("end_reason") or "无说明"
        raise ArtisanTurnError(f"匠人这一轮没有正常结束：{ending}（{reason}）")

    async def _collect(self, workspace: Path) -> RunResult:
        """沙盒已关：先看卡住说明，再按清单导出成果（不跟随符号链接）。"""
        needs = await _read_blocked(workspace)
        if needs is not None:
            return RunResult(manifest=None, files={}, needs=needs)
        if not await asyncio.to_thread(_exists, workspace / MANIFEST_PATH):
            return RunResult(manifest=None, files={}, needs=None)
        raw = (await export_files(workspace, [MANIFEST_PATH],
                                  max_total_bytes=_MANIFEST_MAX_BYTES))[MANIFEST_PATH].content
        try:
            manifest = DeliveryManifest.model_validate_json(raw)
        except ValidationError:
            # 清单不合格交给验收去判（会带着问题退回重做），这里不导出任何文件
            logger.info("交付清单不合格，留给验收：%s", workspace)
            return RunResult(manifest=raw, files={}, needs=None)
        paths = [entry.path for entry in manifest.artifacts]
        budget = self._max_bytes - len(raw)
        if budget < 1:
            raise ValueError("交付清单本身就超过了成果总字节上限")
        exported = await export_files(workspace, paths, max_total_bytes=budget,
                                      max_files=len(paths))
        return RunResult(manifest=raw, files={p: f.content for p, f in exported.items()},
                         needs=None)


async def _root_ending(engine: taifeng.AgentEngine,
                       message: taifeng.UserMessage) -> tuple[str, dict[str, Any]]:
    """提交一条消息，等根轮的终结事件，返回（事件种类, 数据）。

    ``engine.subscribe(submission)`` 遇到 ``call_skill`` 子轮的 ``turn_completed`` 就会提前结束，
    所以这里订阅全部事件、只认本提交的根轮（``is_root``）。挂起（匠人没有等人批准的路子）与
    引擎关停也算终结。订阅在提交之前登记，不会漏掉事件。
    """
    events = engine.subscribe_all()
    first = asyncio.ensure_future(anext(events))
    await asyncio.sleep(0)  # 让订阅者先登记上
    try:
        submission = await engine.submit(message)
        event = await first
        while not _ends_root(event, submission):
            event = await anext(events)
        return event.msg.kind, dict(event.msg.data)
    finally:
        if not first.done():
            first.cancel()
            await asyncio.wait({first})
        if isinstance(events, AsyncGenerator):
            await events.aclose()


def _ends_root(event: taifeng.EventMsg, submission: str) -> bool:
    """这条事件是否结束了本提交的根轮（或引擎关停）。"""
    kind = event.msg.kind
    if kind == "shutdown":
        return True
    if event.submission_id != submission:
        return False
    return kind == "turn_suspended" or (
        kind in {"turn_completed", "turn_failed"} and event.msg.data.get("is_root") is True)


def brief_text(request: RunRequest, listing: list[tuple[str, str]], workspace: str) -> str:
    """交给匠人的那条消息：要求、输入清单、期望成果、必有章节与上次验收的意见。"""
    lines = [f"派工要求：{request.brief}", "",
             f"你的工作区（沙盒里的绝对路径）：{workspace}",
             "跑技能脚本时，脚本的当前目录是脚本自己的目录，读写文件请用以工作区开头的绝对路径。",
             "", "输入（只读）："]
    lines.extend([f"- {path}（{kind}）" for path, kind in listing] or ["- 无"])
    lines.append(f"期望的成果种类：{'、'.join(request.expected) or '不限'}")
    if request.required_sections:
        lines.append(f"必须有的章节：{'、'.join(request.required_sections)}")
    if request.tools:
        lines.append(f"能经玄圃代理用的联网工具：{'、'.join(request.tools)}（沙盒本身断网）")
    if request.feedback:
        lines.extend(["", f"上次交付没有通过验收，请按这些意见改：{request.feedback}"])
    lines.extend(["", f"做完写 {MANIFEST_PATH}；缺材料就写 {BLOCKED_PATH} 后停下。"])
    return "\n".join(lines)


def _tools(handle: SandboxHandle, policy: taifeng.PermissionPolicy, *,
           shell: bool) -> list[taifeng.ToolSpec]:
    """引擎的额外工具：只有在沙盒进程里跑的命令（红线 1、2）。

    刻意不给进程内的文件工具（``file_read`` / ``file_write``）：它们在服务进程里以服务的权限
    读写宿主上的工作区，沙盒里的进程可以在路径检查与打开之间把目录换成符号链接（TOCTOU），
    读写到工作区外。匠人读写文件一律经沙盒里的进程：``shell_exec`` 与技能脚本 ``run_script``。
    """
    if not shell:
        return []
    return [taifeng.make_shell_exec_tool(
        policy=policy, cwd=handle.workspace_inside, env=handle.process_env(),
        executor=handle.executor, timeout_seconds=120.0)]


def _stage_inputs(root: Path, inputs: tuple[JobInput, ...]) -> list[tuple[str, str]]:
    """把输入写进 ``root``（主人的文件在根下，上游成果在 ``relay/<id>/``），之后全部改成只读。

    根下的 ``relay`` 这个名字永远留给上游成果的文件夹：主人的文件叫 ``relay``（不分大小写）时
    改名为 ``relay-2``，两边不会撞。同名按「Unicode 规范化 + 不分大小写」判，大小写不敏感的
    文件系统上也不会撞。返回给匠人看的清单：``inputs/`` 开头的相对路径与种类。阻塞调用，放在线程里跑。
    """
    root.mkdir(parents=True, exist_ok=True)
    listing: list[tuple[str, str]] = []
    taken: set[str] = {_fold(root / RELAY_DIR)}
    for item in inputs:
        if item.relay_from is not None and not _SEGMENT.fullmatch(item.relay_from):
            raise ValueError(f"上游派工 id 不能当目录名：{item.relay_from!r}")
        folder = root if item.relay_from is None else root / RELAY_DIR / item.relay_from
        folder.mkdir(parents=True, exist_ok=True)
        target = _unique(folder / _safe_name(item.name), taken)
        taken.add(_fold(target))
        # O_EXCL + O_NOFOLLOW：只新建，不覆盖、不跟随任何已有的链接
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(item.data)
        listing.append((f"inputs/{target.relative_to(root).as_posix()}",
                        _KIND_OF.get(item.content_type, item.content_type)))
    _make_readonly(root)
    return listing


def _safe_name(name: str) -> str:
    """输入文件名只取最后一段；空、``.``、``..`` 或含控制字符的换成 ``input``。"""
    base = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if base in {"", ".", ".."} or any(ord(ch) < 32 for ch in base):
        return "input"
    return base[:200]


def _fold(path: Path) -> str:
    """判同名用的键：Unicode 规范化后不分大小写（macOS 默认文件系统就是这样比的）。"""
    return unicodedata.normalize("NFC", str(path)).casefold()


def _unique(path: Path, taken: set[str]) -> Path:
    """同一目录下重名（含保留的 ``relay``）时在扩展名前加序号。"""
    candidate, n = path, 2
    while _fold(candidate) in taken:
        candidate = path.with_name(f"{path.stem}-{n}{path.suffix}")
        n += 1
    return candidate


def _make_readonly(root: Path) -> None:
    """文件 ``0o444``、目录 ``0o555``（自底向上，最后是根）。"""
    for current, dirs, files in os.walk(root, topdown=False):
        for name in files:
            os.chmod(os.path.join(current, name), 0o444)
        for name in dirs:
            os.chmod(os.path.join(current, name), 0o555)
    os.chmod(root, 0o555)


def _remove_tree(path: Path) -> None:
    """删整个目录，全程不跟随符号链接（防没被杀掉的沙盒进程把目录换成链接，让服务改到宿主）。

    ``path`` 自身是服务建的、沙盒写不到它的上级，可信；它下面的一切都不可信。删用
    ``shutil.rmtree`` 的基于文件描述符的实现（``avoids_symlink_attacks``）；遇到只读目录删不动时，
    ``_Fixer`` 从根逐段用 ``O_NOFOLLOW`` 打开到上级目录、``fchmod`` 改回可写，再以 ``dir_fd`` 重试。
    平台不支持防链接攻击的删除就拒绝删，不退回按路径删。
    """
    if not os.path.lexists(path):
        return
    if path.is_symlink() or not path.is_dir():
        path.unlink()
        return
    if not shutil.rmtree.avoids_symlink_attacks:
        raise RuntimeError("本平台的 shutil.rmtree 不防符号链接攻击，拒绝删工作区")
    os.chmod(path, stat.S_IRWXU)
    root_fd = os.open(path, _DIR_FLAGS)
    try:
        shutil.rmtree(path, onexc=_Fixer(root_fd, str(path)))
    finally:
        os.close(root_fd)


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class _Fixer:
    """``shutil.rmtree`` 的 ``onexc``：只读目录改回可写、被换成的链接只删链接本身。

    ``base_fd`` 是 ``base`` 这个目录的描述符；``rmtree`` 报上来的路径都以 ``base`` 开头。
    """

    def __init__(self, base_fd: int, base: str) -> None:
        """记下基准目录的描述符与它在报错路径里的写法。"""
        self._fd = base_fd
        self._base = base

    def __call__(self, func: Callable[..., object], path: str, exc: BaseException) -> None:
        """修一次再重试；重试还失败就把错误抛出去（不吞）。"""
        if isinstance(exc, FileNotFoundError):
            return  # 已经没了：正是要的结果
        if not isinstance(exc, OSError):
            raise exc
        parts = os.path.relpath(path, self._base).split(os.sep)
        if parts == ["."] or ".." in parts:
            raise exc  # 基准目录自身或越界的路径：不在这里修
        parent = _open_chain(self._fd, parts[:-1])
        try:
            os.fchmod(parent, stat.S_IRWXU)
            self._retry(func, parent, parts[-1], path)
        finally:
            os.close(parent)

    @staticmethod
    def _retry(func: Callable[..., object], parent: int, name: str, path: str) -> None:
        """在已可写的上级目录里重做：目录就改可写后递归删，其余（含链接）直接 unlink。"""
        if func is os.rmdir:
            os.rmdir(name, dir_fd=parent)
            return
        if not stat.S_ISDIR(os.lstat(name, dir_fd=parent).st_mode):
            os.unlink(name, dir_fd=parent)  # 文件或被换成的符号链接：unlink 不跟随链接
            return
        _chmod_dir(parent, name)
        sub = os.open(name, _DIR_FLAGS, dir_fd=parent)
        try:
            shutil.rmtree(name, dir_fd=parent, onexc=_Fixer(sub, name))
        finally:
            os.close(sub)


def _open_chain(base_fd: int, parts: list[str]) -> int:
    """从 ``base_fd`` 逐段以 ``O_NOFOLLOW`` 打开目录；任何一段是链接都抛 ``OSError``。"""
    fd = os.dup(base_fd)
    for part in parts:
        try:
            child = os.open(part, _DIR_FLAGS, dir_fd=fd)
        finally:
            os.close(fd)
        fd = child
    return fd


def _chmod_dir(parent: int, name: str) -> None:
    """把 ``parent`` 下的真目录 ``name`` 改成可写，不跟随链接。"""
    if os.chmod in os.supports_follow_symlinks:
        os.chmod(name, stat.S_IRWXU, dir_fd=parent, follow_symlinks=False)
        return
    fd = os.open(name, _DIR_FLAGS, dir_fd=parent)  # Linux 没有 lchmod：打开（不跟随）再 fchmod
    try:
        os.fchmod(fd, stat.S_IRWXU)
    finally:
        os.close(fd)


def _exists(path: Path) -> bool:
    """路径在不在（符号链接也算在，交给导出去拒绝）。"""
    return os.path.lexists(path)


async def _read_blocked(workspace: Path) -> str | None:
    """读 ``outputs/blocked.json`` 的 ``needs``；没有这个文件返回 ``None``，格式不对抛错。"""
    if not await asyncio.to_thread(_exists, workspace / BLOCKED_PATH):
        return None
    raw = (await export_files(workspace, [BLOCKED_PATH],
                              max_total_bytes=_BLOCKED_MAX_BYTES))[BLOCKED_PATH].content
    try:
        needs = json.loads(raw.decode("utf-8")).get("needs")
    except (UnicodeDecodeError, json.JSONDecodeError, AttributeError) as exc:
        raise ValueError("outputs/blocked.json 不是 {\"needs\": \"...\"}") from exc
    if not isinstance(needs, str) or not needs.strip():
        raise ValueError("outputs/blocked.json 的 needs 要是一句非空的话")
    return needs.strip()[:_NEEDS_MAX_CHARS]


async def _guarded[T](body: Awaitable[T], cleanup: Callable[[], Awaitable[object]],
                      what: str) -> T:
    """跑 ``body``，无论怎样结束都做 ``cleanup``。

    ``body`` 出错（含被取消）时，收拾出的错只记日志，原错误照抛；``body`` 成功时收拾出错就抛出。
    收拾放在单独的任务里，外面再被取消也会等它做完，再把取消往外抛。
    """
    try:
        result = await body
    except BaseException:
        try:
            await _shielded(cleanup)
        except BaseException:
            logger.exception("出错后%s也失败了", what)
        raise
    await _shielded(cleanup)
    return result


async def _shielded(cleanup: Callable[[], Awaitable[object]]) -> None:
    """在单独任务里做完收拾；期间被取消就等它做完后再抛 ``CancelledError``。"""
    task = asyncio.ensure_future(cleanup())
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError
