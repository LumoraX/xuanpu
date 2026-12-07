"""第三版配置段 ``v3.plugin_host``：插件出进程与按主人托管（M2）。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v3_base import V3Segment


class PluginHostSection(V3Segment):
    """``v3.plugin_host`` 段：插件出进程与按主人托管（M2）。

    Attributes:
        worker_idle_seconds: 进程外 worker 空闲多少秒后收掉（≥ 1）。
        worker_call_timeout_seconds: 一次调 worker 的时限（秒，≥ 1）。
        browser_max_pages: 浏览器沙盒同时最多开几页（≥ 1）。
        sandbox_test_timeout_seconds: 沙盒里跑草稿单测的时限（秒，≥ 1）。
        out_of_process_connections: 第一版的连接移到进程外 worker 里跑。
    """

    worker_idle_seconds: int = Field(default=300, ge=1)
    worker_call_timeout_seconds: int = Field(default=30, ge=1)
    browser_max_pages: int = Field(default=2, ge=1)
    sandbox_test_timeout_seconds: int = Field(default=30, ge=1)
    out_of_process_connections: bool = True


__all__ = ["PluginHostSection"]
