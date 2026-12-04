"""第二版配置段 ``v2.research``：读网页与会诊（N7）。"""

from __future__ import annotations

from server.kernel.config_sections.v2_base import V2Segment


class ResearchSection(V2Segment):
    """``v2.research`` 段：读网页与会诊（N7）。

    Attributes:
        web_read_max_bytes: 读一个网页最多取多少字节。
        web_read_timeout_seconds: 读一个网页的时限（秒）。
        consult_max_artisans: 一次会诊最多请几位匠人。
    """

    web_read_max_bytes: int = 2_000_000
    web_read_timeout_seconds: int = 10
    consult_max_artisans: int = 4


__all__ = ["ResearchSection"]
