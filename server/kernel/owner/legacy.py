"""旧数据迁移与旧会话兼容（设计稿 5.3、5.6）。

**回填**：旧的「租户 → 员工」每人对应一位主人（一人一位主人，不是一个租户一位）。逐租户翻页读全部
员工，没有对应的就建主人（没有登录方式，资料名字取员工显示名，语言时区取缺省）、记对应，再请各线的
``LegacyImportable`` 以主人的私人隔间作用域搬旧数据。已有对应的跳过，所以可以反复跑。旧租户本身
只记一条 INFO「组织玄圃候选」，不建隔间。影子租户（id 是主人 id 的形状）不是旧租户，一律跳过。

**旧会话**：旧登录 cookie 的令牌经旧身份存储认出员工，再经对应认出主人。只读，不碰旧会话的
``last_seen_at``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from server.composition._parts import Lazy
from server.kernel.export import LegacyImportable, LegacyLink
from server.kernel.owner.identity.cookies import login_cookie_name, login_token_hash
from server.kernel.owner.identity.models import UserQuery, UserRecord
from server.kernel.owner.profiles import DEFAULT_LOCALE, DEFAULT_TIMEZONE
from server.kernel.owner.tenancy import is_owner_id

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.kernel.owner.accounts import OwnerAccounts
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import OwnerId, ScopeIssuer
    from server.kernel.storage.controlplane import ControlPlaneStore

_log = logging.getLogger(__name__)

PAGE_SIZE = 100
"""读员工的每页条数。"""

BackfillMode = Literal["dry_run", "apply"]


@dataclass(frozen=True)
class BackfillReport:
    """一次回填的结果。

    Attributes:
        mode: 试运行或真做。
        users: 读到的旧员工总数。
        already_linked: 已有对应、被跳过的。
        to_create: 还没有对应、需要（或试运行时将会）建主人的。
        created: 这次真建了的（试运行恒为 0）。
        imports: 各线导入器报的备注。
    """

    mode: BackfillMode
    users: int
    already_linked: int
    to_create: int
    created: int
    imports: tuple[str, ...]


def _get[T](dep: Lazy[T] | T) -> T:
    """取依赖：组合根的 ``Lazy`` 就现取，否则原样。"""
    if isinstance(dep, Lazy):
        return cast("T", dep.get())
    return dep


class LegacyBackfill:
    """把旧的员工一人一位地迁成主人；幂等。"""

    def __init__(self, *, identity: Lazy[IdentityStore] | IdentityStore,
                 control: Lazy[ControlPlaneStore] | ControlPlaneStore,
                 directory: Lazy[OwnerDirectory] | OwnerDirectory,
                 accounts: Lazy[OwnerAccounts] | OwnerAccounts,
                 importables: Callable[[], Sequence[LegacyImportable]],
                 issuer: Lazy[ScopeIssuer] | ScopeIssuer,
                 clock: Callable[[], datetime]) -> None:
        """依赖都可以是组合根的 ``Lazy`` 或现成对象；``importables`` 每次回填时现取。"""
        self._identity, self._control, self._directory = identity, control, directory
        self._accounts, self._importables = accounts, importables
        self._issuer, self._clock = issuer, clock

    async def _users(self, tenant_id: str) -> list[UserRecord]:
        """翻页读一个租户的全部员工。"""
        out: list[UserRecord] = []
        after: str | None = None
        while True:
            page = await _get(self._identity).list_users(
                tenant_id, UserQuery(after=after, limit=PAGE_SIZE))
            out.extend(page)
            if len(page) < PAGE_SIZE:
                return out
            after = page[-1].user_id

    async def _legacy_tenants(self) -> list[str]:
        """旧租户的 id（排除主人的影子租户）。"""
        tenants = await _get(self._control).list_tenants()
        return [t.tenant_id for t in tenants if not is_owner_id(t.tenant_id)]

    async def _create(self, user: UserRecord) -> LegacyLink:
        """为一名员工建主人并记对应。"""
        owner_id = await _get(self._accounts).register(
            login=None, display_name=user.display_name, email=None,
            locale=DEFAULT_LOCALE, timezone=DEFAULT_TIMEZONE, method=None)
        link = LegacyLink(owner_id=owner_id, tenant_id=user.tenant_id, user_id=user.user_id)
        if not await _get(self._directory).link_legacy(link, self._clock()):
            raise RuntimeError(f"旧员工 {user.tenant_id}/{user.user_id} 的对应已被别处占用")
        return link

    async def _import(self, link: LegacyLink) -> list[str]:
        """请各线导入器以主人的私人隔间作用域搬数据，返回备注。"""
        notes: list[str] = []
        scope = await _get(self._issuer).owner(link.owner_id)
        for importable in self._importables():
            report = await importable.import_legacy(scope, link)
            notes.extend(report.notes)
        return notes

    async def run(self, mode: BackfillMode) -> BackfillReport:
        """跑一遍回填；``dry_run`` 只计数。"""
        users = linked = to_create = created = 0
        imports: list[str] = []
        directory = _get(self._directory)
        for tenant_id in await self._legacy_tenants():
            _log.info("组织玄圃候选：旧租户 %s", tenant_id)
            for user in await self._users(tenant_id):
                users += 1
                if await directory.legacy_link(user.tenant_id, user.user_id) is not None:
                    linked += 1
                    continue
                to_create += 1
                if mode == "apply":
                    imports.extend(await self._import(await self._create(user)))
                    created += 1
        return BackfillReport(mode=mode, users=users, already_linked=linked,
                              to_create=to_create, created=created, imports=tuple(imports))


class LegacySessions:
    """旧登录会话兼容：旧 cookie 令牌 → 主人。"""

    def __init__(self, *, identity: Lazy[IdentityStore] | IdentityStore,
                 control: Lazy[ControlPlaneStore] | ControlPlaneStore,
                 directory: Lazy[OwnerDirectory] | OwnerDirectory,
                 cookie_secure: bool, clock: Callable[[], datetime]) -> None:
        """``cookie_secure`` 决定旧 cookie 的名字。"""
        self._identity, self._control, self._directory = identity, control, directory
        self._secure, self._clock = cookie_secure, clock

    def cookie_name(self) -> str:
        """旧登录 cookie 的名字。"""
        return login_cookie_name(self._secure)

    async def owner_for(self, token: str) -> OwnerId | None:
        """会话有效、员工与租户都启用、有对应时给出主人；否则 None。只读。"""
        identity = _get(self._identity)
        session = await identity.get_login_session(
            login_token_hash(token), now=self._clock().timestamp())
        if session is None:
            return None
        user = await identity.get_user(session.tenant_id, session.user_id)
        if user is None or user.status != "active":
            return None
        tenant = await _get(self._control).get_tenant(session.tenant_id)
        if tenant is None or tenant.status != "active":
            return None
        link = await _get(self._directory).legacy_link(session.tenant_id, session.user_id)
        return None if link is None else link.owner_id


__all__ = ["BackfillMode", "BackfillReport", "LegacyBackfill", "LegacySessions"]
