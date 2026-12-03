"""第一版配置段 ``v1.owner``：主人与账号（L1）：注册、登录、导出与注销。

每个字段都带默认值，没写 ``v1.owner`` 的配置照常加载；字段的含义写在运维手册「第一版配置」一节。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, SecretStr, model_validator

from server.kernel.config_sections._base import LaneSection


class GoogleApp(LaneSection):
    """Google 登录用的 OAuth 应用；两个字段要么都给要么都不给（都不给即不开 Google 登录）。"""

    client_id: str | None = None
    client_secret: SecretStr | None = None

    @model_validator(mode="after")
    def _both_or_none(self) -> GoogleApp:
        """校验成对出现。"""
        if (self.client_id is None) != (self.client_secret is None):
            raise ValueError("google.client_id 与 google.client_secret 要么都给要么都不给")
        return self


class FeishuApp(LaneSection):
    """飞书登录用的应用；``app_id``、``app_secret`` 成对出现，两个地址默认指向飞书公有云。"""

    app_id: str | None = None
    app_secret: SecretStr | None = None
    open_base: str = "https://open.feishu.cn"
    accounts_base: str = "https://accounts.feishu.cn"

    @model_validator(mode="after")
    def _both_or_none(self) -> FeishuApp:
        """校验成对出现。"""
        if (self.app_id is None) != (self.app_secret is None):
            raise ValueError("feishu.app_id 与 feishu.app_secret 要么都给要么都不给")
        return self


class OwnerSection(LaneSection):
    """``v1.owner`` 段：主人与账号（L1）：注册、登录、导出与注销。

    Attributes:
        signup: 注册策略：``open`` 谁都能注册，``invite`` 要邀请或设置令牌，``closed`` 一律不收。
        session_ttl_days: 登录会话有效天数（不滑动）。
        google: Google 登录应用。
        feishu: 飞书登录应用。
        accept_legacy_session: 是否认旧 ``/v1`` 的登录会话。
        legacy_backfill: 旧数据回填：``off`` 不做，``dry_run`` 只报告，``apply`` 真做。
        export_retention_days: 导出包保留天数。
        worker_interval_seconds: 导出、注销、清理工作者的轮询间隔（秒）。
    """

    signup: Literal["open", "invite", "closed"] = "invite"
    session_ttl_days: int = Field(default=30, ge=1, le=365)
    google: GoogleApp = GoogleApp()
    feishu: FeishuApp = FeishuApp()
    accept_legacy_session: bool = False
    legacy_backfill: Literal["off", "dry_run", "apply"] = "off"
    export_retention_days: int = Field(default=7, ge=1)
    worker_interval_seconds: float = Field(default=30.0, gt=0)


__all__ = ["FeishuApp", "GoogleApp", "OwnerSection"]
