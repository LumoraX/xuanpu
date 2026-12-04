"""第二版配置段 ``v2.research``：调研匠人的联网代理、读网页与会诊（N7）。"""

from __future__ import annotations

from pydantic import Field, field_validator

from server.kernel.config_sections.v2_base import V2Segment


class ResearchSection(V2Segment):
    """``v2.research`` 段：读网页、匠人联网代理与会诊（N7 设计稿第 5.8 节）。

    Attributes:
        web_read_max_bytes: 读一个网页最多取多少字节（解压后同样封顶）。
        web_read_timeout_seconds: 读一个网页的时限（秒，含解析、连接、所有跳）。
        consult_max_artisans: 一次会诊最多请几位匠人（2–4）。
        web_search_per_job: 匠人每次尝试至多搜几次。
        web_read_per_job: 匠人每次尝试至多读几页。
        web_read_ports: 读网页只连这些端口。
        web_read_max_redirects: 至多跟几跳重定向。
        web_read_text_chars: 交回的正文至多多少字。
    """

    web_read_max_bytes: int = Field(default=2_000_000, ge=1)
    web_read_timeout_seconds: int = Field(default=10, ge=1, le=60)
    consult_max_artisans: int = Field(default=4, ge=2, le=4)
    web_search_per_job: int = Field(default=8, ge=1, le=20)
    web_read_per_job: int = Field(default=12, ge=1, le=30)
    web_read_ports: tuple[int, ...] = (80, 443)
    web_read_max_redirects: int = Field(default=5, ge=0, le=10)
    web_read_text_chars: int = Field(default=8000, ge=1000, le=20000)

    @field_validator("web_read_ports")
    @classmethod
    def _ports(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        """端口至少一个，都在 1–65535。"""
        if not value or any(not 1 <= p <= 65535 for p in value):
            raise ValueError("web_read_ports 要是 1–65535 里的端口，至少一个")
        return value


__all__ = ["ResearchSection"]
