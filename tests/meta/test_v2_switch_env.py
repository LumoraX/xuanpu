"""``XUANPU_TEST_V2``：第二版开关默认关着；``on`` 把默认值改成开着跑全量，暴露接线问题。"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from tests.conftest import REPO_ROOT, check_switches, v2_forced_on


@pytest.mark.parametrize(("raw", "expected"), [("", False), ("off", False), (" ON ", True),
                                                ("on", True)])
def test_v2_forced_on_parses(raw: str, expected: bool) -> None:
    """空与 off 不动（默认本来就关），on 改成开（不分大小写、去空白）。"""
    assert v2_forced_on(raw) is expected


def test_v2_forced_on_rejects_other_values() -> None:
    """别的取值是用法错误，不当作开着或关着。"""
    with pytest.raises(pytest.UsageError, match="XUANPU_TEST_V2"):
        v2_forced_on("yes")


def test_v1_off_with_v2_on_is_usage_error() -> None:
    """第一版关着又要第二版开着是用法错误；只给其中一个不抛。"""
    with pytest.raises(pytest.UsageError, match="第二版建在第一版上"):
        check_switches("off", "on")
    check_switches("", "on")
    check_switches("off", "")


def test_force_v2_default_on_in_child_process() -> None:
    """在子进程里改默认值（不污染本进程）：``ServerConfig.v2`` 的默认值变成开着。"""
    code = ("from tests.conftest import force_v2_default_on; force_v2_default_on();"
            "from server.kernel.config import ServerConfig;"
            "print(ServerConfig.model_fields['v2'].default.enabled)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=REPO_ROOT, env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
    assert out.stdout.strip() == "True"
