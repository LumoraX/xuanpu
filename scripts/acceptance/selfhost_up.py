"""自托管验收计时：一条命令安装 → 起服务 → 首位主人 → 一条待办 → 一轮对话，十分钟内走完。

步骤：执行安装命令（后台跑，因为 ``xuanpu up`` 前台常驻）→ 等 ``/healthz`` → 从输出取首位主人的
设置链接 → ``POST /v2/auth/signup`` → ``POST /v2/commands/<待办命令>`` → ``POST /v2/conversation/messages``。
每步计时，写 JSON 报告；总时长超过预算（缺省 600 秒）退出码为 1。

``--model-base-url`` 只是记录：模型端点由操作者在界面里配置，脚本不把它传给服务，只写进报告，
说明这次验收对话指向哪个兼容端点。真实整条链路要一台干净机器，本脚本的单测只覆盖计时与规则。
"""
from __future__ import annotations

import argparse
import json
import queue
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
BUDGET_SECONDS = 600.0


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
    """从输出行取设置链接里的 token；不是设置链接行返回 None。"""
    if LINK_PREFIX not in line:
        return None
    url = line.split(LINK_PREFIX, 1)[1].strip()
    values = parse_qs(urlparse(url).query).get("token")
    return values[0] if values else None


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
    """后台跑安装命令，输出逐行放进队列（同时回显）。"""
    proc = subprocess.Popen(command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)
    lines: queue.Queue[str] = queue.Queue()

    def pump() -> None:
        """把子进程输出搬进队列。"""
        assert proc.stdout is not None
        for line in proc.stdout:
            print(line, end="")
            lines.put(line)

    threading.Thread(target=pump, daemon=True).start()
    return proc, lines


def _wait_healthy(base: str, proc: subprocess.Popen[str], timeout: float) -> None:
    """轮询 ``/healthz``；安装进程提前退出或超时都报错。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() not in (None, 0):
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
    parser.add_argument("--base-url", default="http://127.0.0.1:8000", help="服务地址")
    parser.add_argument("--email", default="owner@example.com")
    parser.add_argument("--password", default="acceptance-pass-123")
    parser.add_argument("--todo-command", default="agenda.create_todo",
                        help="创建待办的领域命令名（以日程上下文为准）")
    parser.add_argument("--model-base-url", default="", help="验收用的兼容模型端点；只记入报告")
    parser.add_argument("--budget", type=float, default=BUDGET_SECONDS, help="总时长预算（秒）")
    parser.add_argument("--report", type=Path, default=Path("selfhost-up-report.json"))
    return parser


def _drive(args: argparse.Namespace, timer: StepTimer) -> None:
    """按顺序走完各步骤。"""
    with timer.step("安装并起服务"):
        proc, lines = _start_install(args.install_command)
    base = args.base_url.rstrip("/")
    with timer.step("等待就绪"):
        _wait_healthy(base, proc, args.budget)
    with timer.step("取设置链接"):
        token = _wait_token(lines, 30.0)
    with httpx.Client(base_url=base, timeout=30.0) as client:
        with timer.step("首位主人注册"):
            client.post("/v2/auth/signup", json={"email": args.email, "password": args.password,
                                                 "setup_token": token}).raise_for_status()
        with timer.step("创建一条待办"):
            client.post(f"/v2/commands/{args.todo_command}",
                        json={"title": "验收：第一条待办"}).raise_for_status()
        with timer.step("第一轮对话"):
            client.post("/v2/conversation/messages",
                        data={"request_id": str(uuid.uuid4()), "text": "你好，介绍一下你自己"},
                        files={"_": (None, "")}).raise_for_status()


def main(argv: Sequence[str] | None = None) -> int:
    """入口：返回 0 达标，1 失败或超预算。"""
    args = _build_parser().parse_args(argv)
    timer = StepTimer()
    error: str | None = None
    try:
        _drive(args, timer)
    except (RuntimeError, TimeoutError, httpx.HTTPError) as exc:
        error = f"{type(exc).__name__}: {exc}"
        print(f"验收失败：{error}", file=sys.stderr)
    code = finish(timer.report(), report_path=args.report, budget=args.budget,
                  extra={"model_base_url": args.model_base_url, "error": error})
    return 1 if error else code


if __name__ == "__main__":
    sys.exit(main())
