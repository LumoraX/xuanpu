"""第二版界面的真浏览器走查启动器（N8 稿第 6 节验收 24）：起第二版假服务、跑 ``tests/web/v2/journey_v2.cjs``、留截图与日志。

用法::

    uv run python -m tests.e2e.run_v2 --output /tmp/xuanpu-v2-e2e \\
      --playwright-module /path/to/node_modules/playwright [--browser /path/to/chrome]

假服务是 ``tests/web/v1/mock_v2.py --v2``（挂上 ``tests/web/v2/mock_lines.py``；uvicorn，只绑 ``127.0.0.1``，
随机空闲端口，假时钟）。不进 pytest 默认选择，只靠本机已有的 Node 与 Playwright，不加依赖；没有浏览器时不跑。
无论成败都收掉假服务；浏览器脚本失败时以非零退出。
"""

from __future__ import annotations

import subprocess
import sys

from tests.e2e.run_v1 import ROOT, free_port, parse_args, stop, wait_ready

JOURNEY = ROOT / "tests" / "web" / "v2" / "journey_v2.cjs"
JOURNEY_TIMEOUT = 240


def main(argv: list[str] | None = None) -> int:
    """起第二版假服务、跑浏览器脚本、收服务；返回浏览器脚本的退出码。"""
    args = parse_args(argv)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-m", "tests.web.v1.mock_v2", "--host", "127.0.0.1",
               "--port", str(port), "--v2"]
    with (output / "mock.log").open("wb") as log:
        process = subprocess.Popen(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        try:
            wait_ready(base, process)
            print(f"第二版假服务 {base}；输出 {output}", flush=True)
            journey = subprocess.run(
                ["node", str(JOURNEY), base, str(output), args.playwright_module, args.browser],
                cwd=ROOT, timeout=JOURNEY_TIMEOUT, check=False)
        finally:
            stop(process)
    if journey.returncode != 0:
        print(f"走查失败（退出码 {journey.returncode}），截图与日志在 {output}", flush=True)
    return journey.returncode


if __name__ == "__main__":
    sys.exit(main())
