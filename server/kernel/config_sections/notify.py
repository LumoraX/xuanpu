"""第一版配置段 ``v1.notify``：通知（L11）：投递、静默时段与每日次数。

每个字段都带默认值，并写进运维手册「第一版配置」一节。主人的晨报时间、静默时段与每天次数不在
这里（那是主人自己的设置，存在通用文档里）；这里只有运营方 / 自托管者配的发信通道。
"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class SmtpSection(LaneSection):
    """``v1.notify.smtp``：发信用的 SMTP。

    托管服务（如 Amazon SES）用它的 SMTP 端点，换一组参数即可，不加 SDK。

    Attributes:
        host: SMTP 主机。
        port: 端口，默认 587（STARTTLS）；465 配 ``use_tls: true``。
        starttls: 连上后升级 TLS（``use_tls`` 为真时不用）。
        use_tls: 一连上就是 TLS（465 端口）。
        username: 登录名；不填表示不登录。
        password_secret: 口令在 ``SecretVault`` 里的名字；口令本身不进配置文件。
        password_tenant: 口令所在的保管库租户（运营方保留名下；自托管填主人的 owner_id）。
        from_address: 发件人地址。
        timeout_seconds: 连接与每条命令的超时。
    """

    host: str
    port: int = Field(default=587, ge=1, le=65535)
    starttls: bool = True
    use_tls: bool = False
    username: str | None = None
    password_secret: str | None = None
    password_tenant: str = "operator"  # noqa: S105 —— 这是保管库的租户名，不是口令
    from_address: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    timeout_seconds: float = Field(default=10.0, gt=0)


class NotifySection(LaneSection):
    """``v1.notify`` 段：通知（L11）。

    Attributes:
        smtp: 发信通道；不配表示不发邮件（``email_available=false``，
            事务邮件抛 ``EmailNotConfiguredError``）。
        public_base_url: 邮件里「回到玄圃」的链接；不配用 ``server.public_url``，那也没配才用
            ``http://localhost:8000``。
    """

    smtp: SmtpSection | None = None
    public_base_url: str | None = None


__all__ = ["NotifySection", "SmtpSection"]
