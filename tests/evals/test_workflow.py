"""每晚任务 ``.github/workflows/evals.yml`` 的形状：每晚跑真实模型、三次取多数、总是上传报告、
密钥经配置文件而不是环境变量交给评测器。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "evals.yml"


def _load() -> dict[Any, Any]:
    """读工作流（PyYAML 把键 on 读成 True）。"""
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return loaded


def _steps() -> list[dict[str, Any]]:
    """唯一任务的步骤。"""
    [job] = _load()["jobs"].values()
    steps: list[dict[str, Any]] = job["steps"]
    return steps


def _step(name: str) -> dict[str, Any]:
    """按名字取一步。"""
    return next(s for s in _steps() if s["name"] == name)


def test_nightly_schedule() -> None:
    """定时每天一次，也能手动触发。"""
    triggers = _load()[True]
    assert [entry["cron"] for entry in triggers["schedule"]] == ["0 18 * * *"]
    assert "workflow_dispatch" in triggers


def test_runs_real_model_with_three_runs() -> None:
    """跑 inprocess-v2、真实模型、每场景三次。"""
    command = _step("跑评测")["run"]
    for part in ("python -m evals run", "--adapter inprocess-v2", "--model real", "--runs 3",
                 "--config", "--out evals-report"):
        assert part in command


def test_uploads_report_always() -> None:
    """报告构件在评测失败时也上传。"""
    upload = _step("上传报告")
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["if"].startswith("always()")
    assert upload["with"]["path"] == "xuanpu/evals-report/"


def test_secret_comes_through_config_file() -> None:
    """机密只出现在写配置文件那一步；跑评测那一步不带任何环境变量。"""
    assert "secrets.EVALS_CONFIG" in str(_step("写入评测配置")["env"])
    assert "env" not in _step("跑评测")
    assert all("secrets." not in str(s.get("run", "")) for s in _steps())
