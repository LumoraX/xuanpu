"""推送前端的真脚本行为（验收 11、17）：在 Node 里跑 ``tests/web/push_behavior.cjs``。

放在本线的测试目录里（``tests/web/`` 下其余文件归 N8，裁定 N6-8 只把 ``push_behavior.cjs`` 分给本线）；
订阅号按服务端算法算好传给脚本，核对前端的算法与 ``subscription_id`` 逐字一致。
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from server.kernel.notify.push.subscriptions import subscription_id

SCRIPT = Path(__file__).resolve().parents[4] / "tests" / "web" / "push_behavior.cjs"
ENDPOINT = "https://fcm.googleapis.com/fcm/send/behavior-1"


def test_push_frontend_behavior() -> None:
    """权限只在点按钮时请求、iOS 主屏提示、拒绝过不再请求、换钥匙重订、订阅号一致、SW 的三个处理器。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    env = {**os.environ, "PUSH_EXPECTED_ID": subscription_id(ENDPOINT)}
    result = subprocess.run([node, str(SCRIPT)], capture_output=True, text=True, timeout=120,
                            check=False, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "push behavior passed" in result.stdout, result.stdout + result.stderr
