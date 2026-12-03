"""旧登录身份的注销：主人被抹掉时，迁来的旧员工身份一点不留。

旧的「租户 → 员工」迁成主人之后，旧员工行（飞书等外部身份、本地用户名口令、设置链接、登录会话）
仍留在旧身份存储里。主人注销时，``ExportRunner`` 会对每个 ``LegacyImportable`` 调 ``erase_legacy``；
本类就是身份这一块的那个实现：旧登录方式不搬（``import_legacy`` 只报一条备注），注销时把旧员工
**停用、洗掉显示名、删全部登录会话、删掉外部身份绑定、删掉本地口令凭据与未兑现的设置链接**。

员工行本身留着（只剩停用状态与「已注销」的名字）：控制面的旧数据（用量、审计）还按员工标识引用它。

幂等：每一步重做都无副作用；员工行已不存在时跳过停用与洗名，外部身份与凭据照删。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.export import ImportReport
from server.kernel.owner.deferred import Deferred, resolve

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.export import LegacyLink
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import Scope

ERASED_NAME = "已注销"
"""注销后旧员工的显示名。"""


class LegacyIdentityEraser:
    """旧身份的 ``LegacyImportable``：不搬数据，只在注销时抹掉旧员工身份。"""

    name = "identity"

    def __init__(self, *, identity: Deferred[IdentityStore] | IdentityStore,
                 clock: Callable[[], datetime]) -> None:
        """依赖经构造函数注入；``clock`` 返回带时区的当前时间。"""
        self._identity = identity
        self._clock = clock

    async def import_legacy(self, scope: Scope, link: LegacyLink) -> ImportReport:
        """旧登录方式不搬进主人名下（主人用邮箱或第三方登录），只报一条备注。"""
        return ImportReport(0, 0, ("旧登录方式不搬",))

    async def erase_legacy(self, link: LegacyLink) -> None:
        """让这位旧员工的身份一点不留：停用、洗名字、删会话、删外部身份、删口令凭据与设置链接。

        停用时已经是停用的不改（返回 False 不算错）；员工已不在时跳过停用与洗名，其余照删。
        """
        identity = resolve(self._identity)
        tenant_id, user_id = link.tenant_id, link.user_id
        at = self._clock().timestamp()
        # 员工行会被整租户注销（erase_tenant）删掉：先查，不在就没有可停用、可洗名的；查与改之间
        # 恰好被删时洗名报 NotFoundError 往上抛（这次注销算没办完，重跑时走「不在」这一支）
        if await identity.get_user(tenant_id, user_id) is not None:
            await identity.set_user_status(tenant_id, user_id, "disabled", reason="admin", at=at)
            await identity.update_user_profile(tenant_id, user_id, display_name=ERASED_NAME,
                                               avatar_url=None)
        await identity.delete_user_login_sessions(tenant_id, user_id)
        await identity.erase_user_identities(tenant_id, user_id)
        await identity.credentials.erase_credential(tenant_id, user_id)


__all__ = ["ERASED_NAME", "LegacyIdentityEraser"]
