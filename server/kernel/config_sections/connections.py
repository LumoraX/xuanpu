"""第一版配置段 ``v1.connections``：连接（L5）：飞书、Google 等外部来源。

每个字段都带默认值，所以没写这一段的配置照常加载；没配某一家时连那一家抛
``provider_not_configured``。平台应用的 secret 只以保管库里的密钥名出现，明文不进配置。
"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections._base import LaneSection

_SECRET_NAME = r"^[a-z][a-z0-9-]{0,62}$"
"""密钥名的写法，同 ``server.kernel.secrets.validate_secret_name``。"""


class OAuthAppSection(LaneSection):
    """平台在某一家登记的应用：client id 与 secret 在保管库里的名字。"""

    client_id: str = Field(min_length=1)
    """对方给的应用 id（Google 的 client id、飞书的 app id）。"""
    client_secret_ref: str = Field(pattern=_SECRET_NAME)
    """应用 secret 在保管库（``app_secrets_tenant`` 租户）里的密钥名。"""


class ConnectionsSection(LaneSection):
    """``v1.connections`` 段：回调地址、各家应用、超时、授权尝试与刷新租约的时长。"""

    redirect_base_url: str | None = Field(default=None, pattern=r"^https?://[^\s/]+\S*$")
    """平台对外的地址，如 ``https://xuanpu.example.com``；回调地址是
    ``{它}/v2/connections/{provider}/callback``。不配用 ``server.public_url``，两个都没有就连不了
    任何一家。"""
    return_path: str = "/more/connections"
    """回调处理完后浏览器跳回的界面路径。"""
    app_secrets_tenant: str = "platform"
    """平台应用 secret 存在保管库的哪个租户下。"""
    google: OAuthAppSection | None = None
    """Google 应用；不配就连不了 Google。"""
    feishu: OAuthAppSection | None = None
    """飞书应用；不配就连不了飞书。"""
    http_timeout_seconds: float = Field(default=15.0, gt=0)
    """调对方接口的超时（秒）。"""
    attempt_ttl_seconds: int = Field(default=300, gt=0)
    """一次授权尝试的有效期（秒）。"""
    refresh_lease_seconds: float = Field(default=20.0, gt=0)
    """刷新令牌的租约时长（秒）：同一连接同时只有一个刷新。"""
    google_mail_send: bool = False
    """Google 发信（``gmail.send``）的应用验证通过没有（N1 稿第 5.6 节）。为假时第二版的 Google
    ``mail_send`` 不能打开（``needs_verification``），发邮件只走飞书邮箱；验证通过后运维改成真。
    第二版对外段关着时不起作用。"""

    def with_public_url(self, public_url: str | None) -> ConnectionsSection:
        """回调地址的来源定下来：本段写了 ``redirect_base_url`` 用它，否则用平台的 ``public_url``。

        回调地址只从配置来，不看请求的 Host 头，免得被人借 Host 把授权码引到别处。
        """
        if self.redirect_base_url is not None or public_url is None:
            return self
        return self.model_copy(update={"redirect_base_url": public_url})


__all__ = ["ConnectionsSection", "OAuthAppSection"]
