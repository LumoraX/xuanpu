"""自托管验收计时：一条命令安装 → 起服务 → 首位主人 → 一条待办 → 一轮对话，十分钟内走完。

步骤：执行安装命令（后台跑，因为 ``xuanpu up`` 前台常驻）→ 等 ``/healthz`` → 从输出取首位主人的
设置链接（令牌在 ``#token=`` 片段里）→ ``POST /v2/auth/signup``（带 ``setup_token``，L1 写 ``xp_session``）→ ``POST /v2/commands/<待办命令>`` → ``POST /v2/conversation/messages``。
每步计时，写 JSON 报告；总时长超过预算（缺省 600 秒）退出码为 1。

``--model-base-url`` 经 ``PUT /v2/models/key``（W0b 第 9 节）交给服务，请求体对齐 L10 的
``server.api.v2.usage.KeyBody``：``{provider: "openai_compatible", base_url, api_key}``（多余字段会被拒；
单测用真 ``KeyBody`` 校验，两边漂移即红）。没给 ``--model-base-url`` 就跳过这一步，对话步骤明确报错。
真实整条链路要一台干净机器，本脚本的单测只覆盖计时、规则与请求顺序。
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

import httpx

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

DEFAULT_INSTALL = "curl -fsSL https://github.com/LumoraX/xuanpu/releases/latest/download/install.sh | sh"
LINK_PREFIX = "首位主人的设置链接："
WRITE_HEADERS = {"X-Requested-By": "xuanpu"}
"""写请求带的防跨站头：注册之后都靠 ``xp_session`` cookie，缺它 L1 回 ``403 csrf_rejected``。"""
BUDGET_SECONDS = 600.0
STOP_SECONDS = 10.0
"""收尾时等进程组退出的时限（秒）；到时还在就 SIGKILL。"""


class StepTimer:
    """按顺序记录各步骤耗时；时钟可注入，便于测试。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """``clock`` 返回单调递增的秒数。"""
        self._clock = clock
        self._steps: dict[str, float] = {}

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """记一个步骤；步骤抛错时仍记下耗时，异常照常往外抛。"""
        started = self._clock()
        try:
            yield
        finally:
            self._steps[name] = self._clock() - started

    def report(self) -> dict[str, float]:
        """返回「步骤名 → 秒数」，顺序即执行顺序。"""
        return dict(self._steps)


def parse_setup_token(line: str) -> str | None:
    """从输出行取设置链接里的 token；不是设置链接行、或链接里没有 token 时返回 None。

    L1 的 ``OwnerBootstrap.setup_link`` 把令牌放在片段里（``{public_url}/setup#token=…``，不进服务端
    日志）；查询串里的 ``?token=`` 也认，片段优先。
    """
    if LINK_PREFIX not in line:
        return None
    parts = urlparse(line.split(LINK_PREFIX, 1)[1].strip())
    for raw in (parts.fragment, parts.query):
        values = parse_qs(raw).get("token")
        if values:
            return values[0]
    return None


def finish(steps: dict[str, float], *, report_path: Path, budget: float,
           extra: dict[str, object] | None = None) -> int:
    """写 JSON 报告；总时长超预算返回 1，否则 0。"""
    total = sum(steps.values())
    within = total <= budget
    body: dict[str, object] = {"steps": steps, "total_seconds": total, "budget_seconds": budget,
                               "within_budget": within, **(extra or {})}
    report_path.write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if within else 1


def _start_install(command: str) -> tuple[subprocess.Popen[str], queue.Queue[str]]:
    """后台跑安装命令，输出逐行放进队列（同时回显）。

    放进新的会话（进程组），收尾时整组终止：安装命令是 shell 管道，``xuanpu up`` 是它的孙进程，只终止
    shell 会留下占着端口的孤儿。``PYTHONUNBUFFERED=1`` 让设置链接经管道立刻出来。
    """
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, start_new_session=True, env=env)
    lines: queue.Queue[str] = queue.Queue()

    def pump() -> None:
        """把子进程输出搬进队列。"""
        if proc.stdout is None:
            raise RuntimeError("子进程没有 stdout 管道")
        for line in proc.stdout:
            print(line, end="")
            lines.put(line)

    threading.Thread(target=pump, daemon=True).start()
    return proc, lines


def _group_gone(proc: subprocess.Popen[str], timeout: float) -> bool:
    """在 ``timeout`` 秒内等进程组全部退出；顺手回收组长（僵尸也算组员，不回收组就一直「在」）。"""
    deadline = time.monotonic() + timeout
    while True:
        proc.poll()
        try:
            os.killpg(proc.pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            # macOS：组里只剩正在退出、还没被回收的进程时报 EPERM；不算退完，接着等到时限
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.1)


def stop_group(proc: subprocess.Popen[str], timeout: float = STOP_SECONDS) -> None:
    """终止安装命令的整个进程组：先 SIGTERM，``timeout`` 秒内没全退出就 SIGKILL。

    组长（shell）早已退出也照样向整组发信号（孤儿还在组里）；整组都没了（``ProcessLookupError``）
    就是已经停了。

    Raises:
        TimeoutError: SIGKILL 之后 ``timeout`` 秒仍有组员没退出。
    """
    for sig in (signal.SIGTERM, signal.SIGKILL):
        proc.poll()  # 先回收已退出的组长，免得它的僵尸让整组看着还在
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            break  # 整组都已经退出
        except PermissionError:
            # macOS：组员正在退出时报 EPERM；是否退完由下面按时限确认，确认不了照样升级或报错
            pass
        if _group_gone(proc, timeout):
            break
    else:
        raise TimeoutError(f"进程组 {proc.pid} 收到 SIGKILL 后 {timeout:.0f} 秒仍没退出")
    proc.wait(timeout)


def _wait_healthy(base: str, proc: subprocess.Popen[str] | None, timeout: float) -> None:
    """轮询 ``/healthz``；安装进程提前退出或超时都报错。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() not in (None, 0):
            raise RuntimeError(f"安装命令提前退出，退出码 {proc.returncode}")
        try:
            if httpx.get(f"{base}/healthz", timeout=2.0).status_code == 200:
                return
        except httpx.TransportError:
            pass  # 服务还没起来，继续等；超时会报错，不是吞错
        time.sleep(1.0)
    raise TimeoutError(f"{timeout:.0f} 秒内 {base}/healthz 没就绪")


def _wait_token(lines: queue.Queue[str], timeout: float) -> str:
    """从输出里等设置链接并取出 token。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            line = lines.get(timeout=1.0)
        except queue.Empty:
            continue
        token = parse_setup_token(line)
        if token is not None:
            return token
    raise TimeoutError("输出里没有首位主人的设置链接")


def _build_parser() -> argparse.ArgumentParser:
    """命令行参数。"""
    parser = argparse.ArgumentParser(description="自托管验收：一条命令到第一轮对话，计时并写报告")
    parser.add_argument("--install-command", default=DEFAULT_INSTALL, help="安装并起服务的命令")
    parser.add_argument("--base-url", default="http://127.0.0.1:8420", help="服务地址")
    parser.add_argument("--email", default="owner@example.com")
    parser.add_argument("--password", default="acceptance-pass-123")
    parser.add_argument("--todo-command", default="agenda.create_todo",
                        help="创建待办的领域命令名（以日程上下文为准）")
    parser.add_argument("--model-base-url", default="", help="验收用的兼容模型端点")
    parser.add_argument("--model-api-key", default="fake", help="模型密钥（假端点随意）")
    parser.add_argument("--keep-running", action="store_true", help="结束后不终止安装出的服务")
    parser.add_argument("--budget", type=float, default=BUDGET_SECONDS, help="总时长预算（秒）")
    parser.add_argument("--report", type=Path, default=Path("selfhost-up-report.json"))
    return parser


def _model_key_body(args: argparse.Namespace) -> dict[str, str]:
    """``PUT /v2/models/key`` 的请求体：验收走 OpenAI 兼容端点，字段名与 L10 的 ``KeyBody`` 一致。"""
    return {"provider": "openai_compatible", "base_url": args.model_base_url,
            "api_key": args.model_api_key}


def _drive(args: argparse.Namespace, timer: StepTimer, client: httpx.Client | None = None,
           proc_lines: tuple[subprocess.Popen[str] | None, queue.Queue[str]] | None = None) -> None:
    """按顺序走完各步骤；``client`` 与 ``proc_lines`` 可注入，测试用假传输与假输出。"""
    started = time.monotonic()
    base = args.base_url.rstrip("/")
    with timer.step("安装并等服务就绪"):
        proc, lines = proc_lines if proc_lines is not None else _start_install(args.install_command)
        # 剩余预算给就绪等待，不超过总预算
        _wait_healthy(base, proc, max(1.0, args.budget - (time.monotonic() - started)))
    with timer.step("取设置链接"):
        token = _wait_token(lines, 30.0)
    owned = client is None
    http = client or httpx.Client(base_url=base, timeout=30.0)
    try:
        with timer.step("首位主人注册"):
            http.post("/v2/auth/signup", json={"email": args.email, "password": args.password,
                                               "setup_token": token},
                      headers=WRITE_HEADERS).raise_for_status()
        with timer.step("创建一条待办"):
            http.post(f"/v2/commands/{args.todo_command}",
                      json={"title": "验收：第一条待办"}, headers=WRITE_HEADERS).raise_for_status()
        if args.model_base_url:
            with timer.step("填模型密钥"):
                http.put("/v2/models/key", json=_model_key_body(args),
                         headers=WRITE_HEADERS).raise_for_status()
        with timer.step("第一轮对话"):
            if not args.model_base_url:
                raise RuntimeError("没有给 --model-base-url，无法验收对话")
            http.post("/v2/conversation/messages",
                      data={"request_id": str(uuid.uuid4()), "text": "你好，介绍一下你自己"},
                      files={"_": (None, "")}, headers=WRITE_HEADERS).raise_for_status()
    finally:
        if owned:
            http.close()


def _drive_spawning(args: argparse.Namespace, timer: StepTimer,
                    spawned: list[subprocess.Popen[str]]) -> None:
    """起安装进程并登记，保证无论成败收尾时能终止它。"""
    proc, lines = _start_install(args.install_command)
    spawned.append(proc)
    _drive(args, timer, proc_lines=(proc, lines))


def main(argv: Sequence[str] | None = None) -> int:
    """入口：返回 0 达标，1 失败或超预算。"""
    args = _build_parser().parse_args(argv)
    timer = StepTimer()
    error: str | None = None
    spawned: list[subprocess.Popen[str]] = []
    try:
        _drive_spawning(args, timer, spawned)
    except (RuntimeError, TimeoutError, httpx.HTTPError) as exc:
        error = f"{type(exc).__name__}: {exc}"
        print(f"验收失败：{error}", file=sys.stderr)
    finally:
        if not args.keep_running:
            for proc in spawned:
                stop_group(proc)
    code = finish(timer.report(), report_path=args.report, budget=args.budget,
                  extra={"model_base_url": args.model_base_url, "error": error})
    return 1 if error else code


if __name__ == "__main__":
    sys.exit(main())
