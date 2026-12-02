"""第一版配置段 ``v1.workshop``：匠人（L9）：文件、成果、并行与接力。

每个字段都带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from pathlib import Path  # noqa: TC003 pydantic 字段注解需要运行时类型

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class WorkshopSection(LaneSection):
    """``v1.workshop`` 段：匠人（L9）：文件、成果、并行与接力。

    Attributes:
        max_parallel_jobs: 同时在跑的活儿上限。
        max_job_seconds: 单个活儿最长跑多少秒，超时即失败。
        purge_after_days: 终态工作区保留天数，到期清理。
        sandbox_python: 沙盒里跑技能脚本的解释器。
        extra_readable_roots: 本机后端额外可读的目录（放解释器与依赖）。
        workspace_dir: 工作区根目录；缺省由组合层取 ``<data_dir>/workshop``。
        artisans_dir: 匠人定义目录；缺省由组合层取仓库里的 ``plugins/artisans``。
        max_output_bytes: 单个成果文件大小上限（字节）。
    """

    max_parallel_jobs: int = Field(default=3, ge=1, le=16)
    max_job_seconds: float = Field(default=900, gt=0)
    purge_after_days: int = Field(default=30, ge=1)
    sandbox_python: str = Field(default="python3", min_length=1)
    extra_readable_roots: tuple[Path, ...] = ()
    workspace_dir: Path | None = None
    artisans_dir: Path | None = None
    max_output_bytes: int = Field(default=20 * 1024 * 1024, ge=1)


__all__ = ["WorkshopSection"]
