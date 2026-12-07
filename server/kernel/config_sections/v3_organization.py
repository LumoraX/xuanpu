"""第三版配置段 ``v3.organization``：组织上下文与席位（O2）。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v3_base import V3Segment


class OrganizationSection(V3Segment):
    """``v3.organization`` 段：组织上下文与席位（O2）。

    Attributes:
        max_active_goals: 同时生效的组织目标上限（1–5；ADR 0032 第 15 条「同时不超过 5 条」）。
        default_sla_hours: 新席位默认多久要回（小时，1–720）。
        butler_commands: 组织管家能经命令目录调的命令，默认只有派活到席位。
    """

    max_active_goals: int = Field(default=5, ge=1, le=5)
    default_sla_hours: int = Field(default=24, ge=1, le=720)
    butler_commands: tuple[str, ...] = ("organization.dispatch_seat",)


__all__ = ["OrganizationSection"]
