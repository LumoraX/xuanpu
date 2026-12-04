"""第二版配置段 ``v2.push``：网页推送（N6）。

VAPID 私钥的取法：配置里给了就用；没给就从 ``SecretVault``（租户 ``vapid_tenant``、名字
``vapid_secret_name``）取；再取不到就生成一把存进去（裁定 N6-3）。
"""

from __future__ import annotations

from pydantic import SecretStr  # noqa: TC002 —— pydantic 在运行时解析字段类型

from server.kernel.config_sections.v2_base import V2Segment


class PushSection(V2Segment):
    """``v2.push`` 段：网页推送（N6）。

    Attributes:
        vapid_public_key: VAPID 公钥；不给就按上面的顺序取。
        vapid_private_key: VAPID 私钥；不给就按上面的顺序取。
        vapid_subject: VAPID 联系方式；不给就用 ``https`` 的 ``public_url``。
        ttl_seconds: 推送在推送服务里最多留多少秒。
        vapid_tenant: 私钥所在的密钥库租户。
        vapid_secret_name: 私钥在密钥库里的名字。
        endpoint_hosts: 订阅地址只认这些推送服务的主机（``*.`` 开头是子域通配）。
        max_devices: 每位主人最多登记几台设备。
        max_per_hour: 每位主人每小时最多推几条。
        recheck_seconds: 推送前再核对一次的间隔（秒）。
    """

    vapid_public_key: str | None = None
    vapid_private_key: SecretStr | None = None
    vapid_subject: str | None = None
    ttl_seconds: int = 3600
    vapid_tenant: str = "operator"
    vapid_secret_name: str = "push-vapid-private"
    endpoint_hosts: tuple[str, ...] = (
        "fcm.googleapis.com",
        "updates.push.services.mozilla.com",
        "web.push.apple.com",
        "*.push.apple.com",
        "*.notify.windows.com",
    )
    max_devices: int = 10
    max_per_hour: int = 30
    recheck_seconds: int = 90


__all__ = ["PushSection"]
