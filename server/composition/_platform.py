"""平台端口：现有平台（``server.platform.Platform``）已经打开的几样存储，交给第一版各线用。

这几样不由任何组合模块提供，而由应用的生命周期在 ``Composer.run()`` 之前用
``Composer.provide_platform`` 交出（见 ``server/api/app.py``）。``compose_all`` 收尾时把它们算作
「会有的」，所以各线可以照常 ``require`` 它们；处理函数、``on_ready``、工作者里 ``get()`` 才取得到。

文件名以 ``_`` 开头，不会被 ``compose_all`` 当成组合模块调用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.kernel.owner.identity.credential_store import CredentialStore
from server.kernel.owner.identity.store import IdentityStore
from server.kernel.secrets import SecretVault
from server.kernel.storage.controlplane.store import ControlPlaneStore
from server.kernel.storage.objectstore import ObjectStore

if TYPE_CHECKING:
    from server.platform import Platform

PLATFORM_PORTS: tuple[type[Any], ...] = (
    SecretVault, ControlPlaneStore, IdentityStore, CredentialStore, ObjectStore)
"""由平台提供的端口：密钥库、控制面存储、身份存储、凭据存储、对象存储。"""


def platform_port_impls(platform: Platform) -> dict[type[Any], object]:
    """从打开的平台里取出各平台端口的实现。"""
    identity: IdentityStore = platform.identity.store
    return {
        SecretVault: platform.vault,
        ControlPlaneStore: platform.store,
        IdentityStore: identity,
        CredentialStore: identity.credentials,
        ObjectStore: platform.objects,
    }


__all__ = ["PLATFORM_PORTS", "platform_port_impls"]
