"""组合模块 ``push``：第 3 波 N6（浏览器推送）。段关着时什么都不登记。

段开关是 ``v2.push.enabled``，生效还要第一版与第二版总开关都开着（``Composer.v2_active``）。生效时：

- 先定 VAPID 联系地址：``v2.push.vapid_subject``，没给用 ``https`` 的 ``server.public_url``；两样都没有
  就记一条 WARNING「推送缺联系地址（v2.push.vapid_subject），先不开」，什么都不登记（``/v2/push/*``
  因此 404、通知线也不认 ``web_push``）——不阻塞启动，也不悄悄当作开着（契约稿第 12.1 节）；
- 交出 ``PushHandle``（通知线 ``notify`` 与 ``/v2/push/*`` 用）；
- 登记 ``notify.remove_push_subscription`` 与查询 ``notify.push_subscriptions``；
- 就绪时按「配置 → 保管库（租户 ``vapid_tenant``）→ 生成并存入」取 VAPID 密钥；配置自相矛盾时
  ``VapidConfigError`` 让启动失败（配错了要暴露）。

``push_subject`` 也给 ``notify`` 组合模块用：两边按同一个判断决定推送开没开。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.kernel.errors import ConflictError
from server.kernel.notify.push.forms import commands, queries
from server.kernel.notify.push.service import PushHandle, WebPush
from server.kernel.notify.push.vapid import resolve_subject
from server.kernel.owner.ports import OwnerProfiles
from server.kernel.owner.tenancy import Tenant
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane.store import ControlPlaneStore
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.config_sections.v2_push import PushSection

logger = logging.getLogger(__name__)


def push_subject(composer: Composer) -> str | None:
    """推送生效时的 VAPID 联系地址；段不生效、或没有联系地址交回 None。"""
    if not composer.v2_active("push"):
        return None
    section = cast("PushSection", composer.v2_section("push"))
    try:
        public_url = composer.server.public_url
    except RuntimeError:
        # 只有测试里的组合根没有完整配置：此时没有对外地址可言
        public_url = None
    return resolve_subject(section, public_url)


def compose(composer: Composer) -> None:
    """第 3 波 N6 的组合模块；段关着、或缺联系地址时什么都不登记。"""
    if not composer.v2_active("push"):
        return
    subject = push_subject(composer)
    if subject is None:
        logger.warning("推送缺联系地址（v2.push.vapid_subject），先不开")
        return
    section = cast("PushSection", composer.v2_section("push"))
    storage = composer.require(Storage)
    profiles = composer.require(OwnerProfiles)
    vault = composer.require(SecretVault)
    now = clock_of(composer)
    handle = PushHandle(lambda: WebPush(storage=storage.get(), section=section,
                                        subject=subject, profiles=profiles.get(), now=now))
    composer.provide(PushHandle, handle)
    for spec in commands(handle.get):
        composer.register_command(spec)
    for query in queries(handle.get):
        composer.register_query(query)

    async def load_keys(_: Composer) -> None:
        """资源都打开之后：确保 VAPID 租户行存在（Postgres 密钥表有外键），再取（或生成）VAPID 密钥。"""
        control = composer.ports().get(ControlPlaneStore)
        if control is not None:
            try:
                await cast("ControlPlaneStore", control).create_tenant(
                    Tenant(tenant_id=section.vapid_tenant, name=section.vapid_tenant,
                           created_at=now().timestamp()))
            except ConflictError:
                pass
        await handle.get().ensure_keys(vault.get())

    composer.on_ready(load_keys)
