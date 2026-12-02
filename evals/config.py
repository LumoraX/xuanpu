"""评测配置文件（YAML）：经 ``--config`` 传入，评测器不读环境变量（设计稿第 5 节）。

真实模型的密钥只出现在这份文件里（每晚任务由仓库机密写进运行器的临时目录）；它是 ``SecretStr``，
打印、报告里都不会出现明文。

例::

    runs: 3
    model: {provider: anthropic, api_key: sk-..., models: {balanced: ...}}
    http: {base_url: http://127.0.0.1:8000}
    legacy: {base_url: http://127.0.0.1:8000, bearer_token: ...}
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr

if TYPE_CHECKING:
    from pathlib import Path


class _Section(BaseModel):
    """配置各段的公共设置：不收未知字段（写错键名要响）。"""

    model_config = ConfigDict(extra="forbid", frozen=True)


class HttpTarget(_Section):
    """``http-v2`` 适配器对着的服务：要开着测试认证（``v1.test_auth``）。"""

    base_url: str = Field(min_length=1)
    owner_header: str = "X-Test-Owner"
    timeout_seconds: float = Field(default=60.0, gt=0)


class LegacyTarget(_Section):
    """``legacy-v1`` 适配器对着的旧服务与员工凭据。"""

    base_url: str = Field(min_length=1)
    bearer_token: SecretStr
    timeout_seconds: float = Field(default=120.0, gt=0)


class RealModel(_Section):
    """真实模型：团队评测用的那一家（经 L10 的 ``models.set_key`` 写入）。"""

    provider: str = Field(min_length=1)
    api_key: SecretStr
    base_url: str | None = None
    models: dict[str, str] = Field(default_factory=dict)


class EvalConfig(_Section):
    """一次评测运行的配置。"""

    runs: int = Field(default=1, ge=1, le=9)
    include_v2: bool = True
    max_scenarios: int | None = Field(default=None, ge=1)
    http: HttpTarget | None = None
    legacy: LegacyTarget | None = None
    model: RealModel | None = None


def load_config(path: Path | None) -> EvalConfig:
    """读配置文件；不给路径时用缺省配置。文件不是一个映射、或有不认识的键都报错。"""
    if path is None:
        return EvalConfig()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return EvalConfig()
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: 评测配置要是一个 YAML 映射")
    return EvalConfig.model_validate(raw)


__all__ = ["EvalConfig", "HttpTarget", "LegacyTarget", "RealModel", "load_config"]
