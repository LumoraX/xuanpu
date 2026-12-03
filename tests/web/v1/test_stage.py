"""舞台：在 Node 里跑整页首页上的舞台真脚本行为测试（验收第 6 节第 7 条）。"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.fakes.experience_samples import STAGE_EVENT_INVALID


def test_stage_behavior() -> None:
    """缺 event_ref 不画且警告一次、等你定、没有 WebGL 2 降档、帧慢降档、皮肤抛错退回小院、偏好走 PUT /v2/me/preferences、普通视图没有 DAG。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    # 反例取自契约样本（缺 event_ref 的那一条），不取夹具
    missing = next(sample for sample in STAGE_EVENT_INVALID if "event_ref" not in sample)
    result = subprocess.run(
        [node, str(Path(__file__).with_name("stage_behavior.cjs")), json.dumps(missing, ensure_ascii=False)],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stage behavior passed" in result.stdout, result.stdout + result.stderr
