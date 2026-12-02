"""旧登录身份的注销：主人被抹掉时，迁来的旧员工身份也要不能再用。

旧的「租户 → 员工」迁成主人之后，旧员工行（飞书绑定、本地用户名口令、登录会话）仍留在旧身份存储
里。主人注销时，``ExportRunner`` 会对每个 ``LegacyImportable`` 调 ``erase_legacy``；本类就是身份这一块
的那个实现：旧登录方式不搬（``import_legacy`` 只报一条备注），注销时把旧员工**停用、洗掉显示名、删
全部登录会话、把口令换成随机值**，使旧口令与旧 cookie 都不能再用。

**做不到的部分（契约变更请求 3）**：飞书外部身份行与本地用户名现有接口删不掉，需要
``IdentityStore.erase_user_identities`` 与 ``CredentialStore.erase_credential``，落地后在这里改调它们。
在那之前这些行还在，但员工已停用、口令是随机值，凭它们登不进来。

幂等：每一步重做都无副作用；员工已不存在（``NotFoundError``）算做完。
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from server.kernel.errors import NotFoundError
from server.kernel.export import ImportReport
from server.kernel.owner.deferred import Deferred, resolve

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.export import LegacyLink
    from server.kernel.owner.identity.passwords import PasswordHashing
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import Scope

ERASED_NAME = "已注销"
"""注销后旧员工的显示名。"""
RANDOM_SECRET_BYTES = 32
"""换掉旧口令用的随机秘密的字节数。"""


class LegacyIdentityEraser:
    """旧身份的 ``LegacyImportable``：不搬数据，只在注销时让旧员工身份失效。"""

    name = "identity"

    def __init__(self, *, identity: Deferred[IdentityStore] | IdentityStore,
                 hashing: PasswordHashing, clock: Callable[[], datetime]) -> None:
        """依赖经构造函数注入；``clock`` 返回带时区的当前时间。"""
        self._identity = identity
        self._hashing = hashing
        self._clock = clock

    async def import_legacy(self, scope: Scope, link: LegacyLink) -> ImportReport:
        """旧登录方式不搬进主人名下（主人用邮箱或第三方登录），只报一条备注。"""
        return ImportReport(0, 0, ("旧登录方式不搬",))

    async def erase_legacy(self, link: LegacyLink) -> None:
        """让这位旧员工的身份失效：停用、洗名字、删会话、口令换成随机值。

        停用时已经是停用的不改（返回 False 不算错）；员工已不在算做完。
        """
        identity = resolve(self._identity)
        tenant_id, user_id = link.tenant_id, link.user_id
        at = self._clock().timestamp()
        try:
            await identity.set_user_status(tenant_id, user_id, "disabled", reason="admin", at=at)
            await identity.update_user_profile(tenant_id, user_id, display_name=ERASED_NAME,
                                               avatar_url=None)
            await identity.delete_user_login_sessions(tenant_id, user_id)
            if await identity.credentials.get_credential(tenant_id, user_id) is not None:
                # 有本地凭据：旧口令作废；顺带删掉这名员工未兑现的设置链接（set_password 的语义）
                random_hash = await self._hashing.hash(secrets.token_urlsafe(RANDOM_SECRET_BYTES))
                await identity.credentials.set_password(tenant_id, user_id, random_hash, at=at)
        except NotFoundError:
            return


__all__ = ["ERASED_NAME", "LegacyIdentityEraser"]
