"""互联数据的导出与注销（O1 设计稿第 4 节）。

- 导出：文档集合由 ``DocumentExportable`` 统一导出；Ed25519 私钥留在 ``SecretVault`` 中，**绝不进入**
  明文导出包（防止导出包泄露导致身份冒充）；
- 注销：先对本主人名下所有 ``active`` 绑定尽力发送一次 ``member.leave`` 通知对端，再删除保管库里的
  ``fed-ed25519-private`` 私钥并清掉路由缓存（文档集合随后由 ``DocumentExportable.erase`` 删净）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from server.kernel.errors import PlatformError
from server.kernel.federation.store import PRIVATE_KEY_SECRET_NAME

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.export import ExportSink
    from server.kernel.federation.identity_service import VaultFederationIdentity
    from server.kernel.federation.ports import MembershipRegistry
    from server.kernel.scope import Scope
    from server.kernel.secrets import SecretVault

logger = logging.getLogger(__name__)


class FederationExportable:
    """互联的 ``Exportable`` 实现：不导出私钥，注销时尽力通知对端并销毁私钥。"""

    name = "federation"

    def __init__(
        self,
        *,
        registry: Callable[[], MembershipRegistry],
        vault: Callable[[], SecretVault],
        identity: Callable[[], VaultFederationIdentity],
    ) -> None:
        """注入成员绑定服务、密钥保管库与身份服务。"""
        self._registry = registry
        self._vault = vault
        self._identity = identity

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """私钥不进明文导出包；互联公开文档已由 ``DocumentExportable`` 统一导出。"""
        del scope, sink

    async def erase(self, scope: Scope) -> None:
        """注销主人：尽力对全部活跃绑定发 ``member.leave``，然后销毁私钥并清缓存。"""
        reg = self._registry()
        active = await reg.list_bindings(scope, state="active")
        for binding in active:
            try:
                await reg.leave(scope, binding.binding_id, reason="owner_erased")
            except PlatformError as exc:
                # 远端离线或已退出时不阻断注销，留结构化警告后继续销毁本地身份
                logger.warning(
                    "注销主人 %s 时向绑定 %s 通知退出失败（%s），继续销毁私钥",
                    scope.owner_id,
                    binding.binding_id,
                    exc.code,
                )
        await self._vault().delete(str(scope.owner_id), PRIVATE_KEY_SECRET_NAME)
        self._identity().evict_owner(scope.owner_id)


__all__ = ["FederationExportable"]
