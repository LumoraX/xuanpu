"""第三版配置段 ``v3.market``：官方市场与插件签名（M1）。"""

from __future__ import annotations

from pathlib import Path  # noqa: TC003 —— pydantic 运行时解析字段类型
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from server.kernel.config_sections.v3_base import V3Segment
from spec.signing import public_key_raw


class MarketSection(V3Segment):
    """``v3.market`` 段：官方市场与插件签名（M1）。

    Attributes:
        index_url: 官方市场目录地址（非空时必须为 HTTPS）。
        official_public_keys: 信任的官方签名公钥（``ed25519:<base64url>``）；空表示还没有可信根，
            一切官方验签都不通过（失败即安全）。
        mirror_dirs: 离线签名包镜像目录，与在线目录走同一套验签。
        fetch_timeout_seconds: 拉目录与下载包的时限（秒，≥ 1）。
        max_archive_bytes: 一个插件包最大多少字节（≥ 1）。
    """

    index_url: str = "https://market.lumorax.ai/v1/index.json"
    official_public_keys: tuple[str, ...] = ()
    mirror_dirs: tuple[Path, ...] = ()
    fetch_timeout_seconds: int = Field(default=15, ge=1)
    max_archive_bytes: int = Field(default=20_000_000, ge=1)

    @field_validator("index_url")
    @classmethod
    def _check_index_url(cls, value: str) -> str:
        """非空 ``index_url`` 必须使用 HTTPS 且包含主机名（允许空串表示纯离线镜像模式）。"""
        stripped = value.strip()
        if not stripped:
            return ""
        parsed = urlsplit(stripped)
        if parsed.scheme.lower() != "https" or not parsed.hostname:
            raise ValueError(f"v3.market.index_url 必须是合法的 https:// 地址：{value!r}")
        return stripped

    @field_validator("official_public_keys")
    @classmethod
    def _check_official_keys(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """每把配置的官方根公钥必须是合法的 ``ed25519:<base64url>``（32 字节原始公钥）。"""
        for key in value:
            public_key_raw(key)
        return value


__all__ = ["MarketSection"]
