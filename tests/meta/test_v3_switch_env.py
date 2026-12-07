"""``XUANPU_TEST_V3``：第三版开关默认关着；``on`` 把第三版与第二版的默认值都改成开着跑全量。"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest

from tests.conftest import REPO_ROOT, check_switches, v3_forced_on

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(("raw", "expected"), [("", False), ("off", False), (" ON ", True),
                                                ("on", True)])
def test_v3_forced_on_parses(raw: str, expected: bool) -> None:
    """空与 off 不动（默认本来就关），on 改成开（不分大小写、去空白）。"""
    assert v3_forced_on(raw) is expected


def test_v3_forced_on_rejects_other_values() -> None:
    """别的取值是用法错误，不当作开着或关着。"""
    with pytest.raises(pytest.UsageError, match="XUANPU_TEST_V3"):
        v3_forced_on("yes")


def test_v3_on_with_v1_off_is_usage_error() -> None:
    """第一版关着又要第三版开着是用法错误。"""
    with pytest.raises(pytest.UsageError, match="第三版建在第一、二版上"):
        check_switches("off", "", "on")


def test_v3_on_with_v2_off_is_usage_error() -> None:
    """显式把第二版写成关、又要第三版开着是用法错误（不区分大小写、去空白）。"""
    with pytest.raises(pytest.UsageError, match="第三版建在第一、二版上"):
        check_switches("", "off", "on")
    with pytest.raises(pytest.UsageError, match="第三版建在第一、二版上"):
        check_switches("on", " OFF ", "on")


def test_v3_on_alone_or_with_v2_on_is_fine() -> None:
    """只给第三版、或同时给第二版开着都不抛；第三版关着时照第二版的老规矩。"""
    check_switches("", "", "on")
    check_switches("on", "on", "on")
    check_switches("off", "off", "off")
    check_switches("off", "", "")


def test_force_v3_default_on_in_child_process() -> None:
    """在子进程里改默认值（不污染本进程）：``ServerConfig`` 的第二版与第三版默认值都变成开着。"""
    code = ("from tests.conftest import force_v3_default_on; force_v3_default_on();"
            "from server.kernel.config import ServerConfig;"
            "from server.kernel.config_sections import V2Config, V3Config;"
            "f = ServerConfig.model_fields;"
            "print(f['v2'].default.enabled, f['v3'].default.enabled,"
            " V2Config().enabled, V3Config().enabled)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=REPO_ROOT, env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
    assert out.stdout.strip() == "True True True True"


_SAMPLE = '''
import pytest


@pytest.mark.v3_off
def test_needs_v3_default_off():
    """只带 v3_off 标记的样例用例。"""


@pytest.mark.v2_off
def test_needs_v2_default_off():
    """只带 v2_off 标记的样例用例。"""


def test_plain():
    """不带开关标记的样例用例。"""
'''


@pytest.mark.parametrize(("value", "skipped"), [("on", 2), ("", 0)])
def test_v3_off_marker_skipped_when_on(tmp_path: Path, value: str, skipped: int) -> None:
    """``XUANPU_TEST_V3=on`` 时 ``v3_off`` 与 ``v2_off`` 的用例跳过、写明原因；不设时都跑。"""
    sample = tmp_path / "test_sample_v3.py"
    sample.write_text(_SAMPLE, encoding="utf-8")
    env = {k: v for k, v in os.environ.items()
           if k not in ("XUANPU_TEST_V1", "XUANPU_TEST_V2", "XUANPU_TEST_V3")}
    env["XUANPU_TEST_V3"] = value
    done = subprocess.run(  # noqa: S603 —— 参数固定
        [sys.executable, "-m", "pytest", "-c", str(REPO_ROOT / "pyproject.toml"), "-p", "tests.conftest",
         "-p", "no:cacheprovider", "-q", "-rs", str(sample)],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    if skipped:
        assert f"{skipped} skipped" in done.stdout
        assert "[v3_off] XUANPU_TEST_V3=on" in done.stdout
        assert "[v2_off] XUANPU_TEST_V3=on" in done.stdout
    else:
        assert "skipped" not in done.stdout
