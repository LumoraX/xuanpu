"""第三版配置段 ``v3.market``：官方市场与插件签名（M1）。"""

from __future__ import annotations

from pathlib import Path  # noqa: TC003 —— pydantic 运行时解析字段类型

from pydantic import Field

from server.kernel.config_sections.v3_base import V3Segment


class MarketSection(V3Segment):
    """``v3.market`` 段：官方市场与插件签名（M1）。

    Attributes:
        index_url: 官方市场目录地址。
        official_public_keys: 信任的官方签名公钥（``ed25519:<base64url>``）；空表示还没有可信根，
            一切官方验签都不通过（M1 填上官方根公钥）。
        mirror_dirs: 离线签名包镜像目录，与在线目录走同一套验签。
        fetch_timeout_seconds: 拉目录与下载包的时限（秒，≥ 1）。
        max_archive_bytes: 一个插件包最大多少字节（≥ 1）。
    """

    index_url: str = "https://market.lumorax.ai/v1/index.json"
    official_public_keys: tuple[str, ...] = ()
    mirror_dirs: tuple[Path, ...] = ()
    fetch_timeout_seconds: int = Field(default=15, ge=1)
    max_archive_bytes: int = Field(default=20_000_000, ge=1)


__all__ = ["MarketSection"]
