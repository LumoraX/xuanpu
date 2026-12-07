"""第三版配置段 ``v3.compartments``：隔间、跨隔间与退出（O3）。"""

from __future__ import annotations

from server.kernel.config_sections.v3_base import V3Segment


class CompartmentsSection(V3Segment):
    """``v3.compartments`` 段：隔间、跨隔间与退出（O3）。

    Attributes:
        purge_cache_on_exit: 退出组织时默认清掉该隔间的工作缓存与组织引用（本人笔记保留）。
        butler_commands: 成员管家能经命令目录调的命令，默认只有回应组织交办。
    """

    purge_cache_on_exit: bool = True
    butler_commands: tuple[str, ...] = ("compartments.respond_assignment",)


__all__ = ["CompartmentsSection"]
