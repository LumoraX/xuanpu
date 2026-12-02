"""``v1.workshop`` 配置段的默认值与严格性。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from server.kernel.config_sections.workshop import WorkshopSection


def test_workshop_section_defaults() -> None:
    """各字段默认值固定，多余键被拒绝。"""
    section = WorkshopSection()
    assert section.max_parallel_jobs == 3
    assert section.max_job_seconds == 900
    assert section.purge_after_days == 30
    assert section.sandbox_python == "python3"
    assert section.extra_readable_roots == ()
    assert section.workspace_dir is None
    assert section.artisans_dir is None
    assert section.max_output_bytes == 20 * 1024 * 1024
    with pytest.raises(ValidationError):
        WorkshopSection(unknown_key=1)  # type: ignore[call-arg]


def test_workshop_section_bounds() -> None:
    """并行数、秒数、保留天数、输出上限、解释器有取值范围。"""
    for bad in ({"max_parallel_jobs": 0}, {"max_parallel_jobs": 17},
                {"max_job_seconds": 0}, {"purge_after_days": 0},
                {"max_output_bytes": 0}, {"sandbox_python": ""}):
        with pytest.raises(ValidationError):
            WorkshopSection(**bad)
    assert WorkshopSection(workspace_dir=Path("/x")).workspace_dir == Path("/x")
