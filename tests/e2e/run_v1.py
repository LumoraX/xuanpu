"""第一版主壳的真浏览器验收启动器：起假服务、跑 ``v1_journey.cjs``、留截图与日志。

用法::

    uv run python tests/e2e/run_v1.py --output /tmp/xuanpu-v1-e2e \\
      --playwright-module /path/to/node_modules/playwright [--browser /path/to/chrome]

假服务是 ``tests/web/v1/mock_v2.py``（uvicorn，只绑 ``127.0.0.1``，随机空闲端口，真实时钟）。
不进 pytest 默认选择（本目录没有 ``test_*.py``），只靠本机已有的 Node 与 Playwright，不加依赖。
无论成败都收掉假服务；浏览器脚本失败时以非零退出。
"""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
JOURNEY = Path(__file__).with_name("v1_journey.cjs")
READY_TRIES = 100
READY_PAUSE = 0.1
JOURNEY_TIMEOUT = 240


def free_port() -> int:
    """向系统要一个回环地址上的空闲端口。"""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_ready(base: str, process: subprocess.Popen[bytes]) -> None:
    """限时等假服务能回登录页；进程提前退出或 10 秒内没就绪都报错。"""
    for _ in range(READY_TRIES):
        if process.poll() is not None:
            raise RuntimeError("假服务提前退出，请看输出目录里的 mock.log")
        try:
            if httpx.get(base + "/login", timeout=1, trust_env=False).is_success:
                return
        except httpx.TransportError:
            pass
        time.sleep(READY_PAUSE)
    raise TimeoutError("假服务在 10 秒内没有就绪")


def stop(process: subprocess.Popen[bytes]) -> None:
    """先礼后兵地收掉假服务。"""
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """命令行参数：输出目录、Playwright 模块路径、可选的浏览器可执行文件。"""
    parser = argparse.ArgumentParser(description="xuanpu v1 real-browser acceptance")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--playwright-module", required=True)
    parser.add_argument("--browser", default="")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """起假服务、跑浏览器脚本、收服务；返回浏览器脚本的退出码。"""
    args = parse_args(argv)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-m", "tests.web.v1.mock_v2", "--host", "127.0.0.1",
               "--port", str(port), "--real-clock"]
    with (output / "mock.log").open("wb") as log:
        process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        try:
            wait_ready(base, process)
            print(f"假服务 {base}；输出 {output}", flush=True)
            journey = subprocess.run(
                ["node", str(JOURNEY), base, str(output), args.playwright_module, args.browser],
                cwd=ROOT, timeout=JOURNEY_TIMEOUT, check=False)
        finally:
            stop(process)
    if journey.returncode != 0:
        print(f"验收失败（退出码 {journey.returncode}），截图与日志在 {output}", flush=True)
    return journey.returncode


if __name__ == "__main__":
    sys.exit(main())
