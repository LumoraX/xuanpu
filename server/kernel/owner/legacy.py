"""旧数据迁移与旧会话兼容（设计稿 5.3、5.6）。

**回填**：旧的「租户 → 员工」每人对应一位主人（一人一位主人，不是一个租户一位）。逐租户翻页读全部
员工，没有对应的就建主人（没有登录方式，资料名字取员工显示名，语言时区取缺省）、记对应，再请各线的
``LegacyImportable`` 以主人的私人隔间作用域搬旧数据。已有对应的跳过，所以可以反复跑；对应指向的主人不是 ``active``（注销中或已注销）的，不建新主人、
不导入（墓碑保留旧对应正是为此：它只含不透明的 id，删了下一轮回填就会把已注销的人再建出来）。旧租户本身
只记一条 INFO「组织玄圃候选」，不建隔间。影子租户（id 是主人 id 的形状）不是旧租户，一律跳过。

导入器（``LegacyImportable.import_legacy``）必须**幂等**：成功后才在主人名下写完成记录，导入与记录
之间崩溃，下一轮回填会把同一个导入器再跑一遍。

**旧会话**：旧登录 cookie 的令牌经旧身份存储认出员工，再经对应认出主人。只读，不碰旧会话的
``last_seen_at``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from server.kernel.export import LegacyImportable, LegacyLink
from server.kernel.owner.deferred import Deferred, resolve
from server.kernel.owner.identity.cookies import login_cookie_name, login_token_hash
from server.kernel.owner.identity.models import UserQuery, UserRecord
from server.kernel.owner.profiles import DEFAULT_LOCALE, DEFAULT_TIMEZONE
from server.kernel.owner.tenancy import is_owner_id
from server.kernel.scope import OWNER_LABEL, OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.kernel.owner.accounts import OwnerAccounts
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import OwnerId, ScopeIssuer
    from server.kernel.storage.controlplane import ControlPlaneStore
    from server.kernel.storage.ports import Storage

_log = logging.getLogger(__name__)

IMPORT_COLLECTION = "owner.legacy_import"
"""主人名下记「某个导入器已完成」的集合，文档 id 是导入器名。"""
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
        failed: 失败的导入，形如 ``租户/员工:导入器``；下次回填会重试。
    """

    mode: BackfillMode
    users: int
    already_linked: int
    to_create: int
    created: int
    imports: tuple[str, ...]
    failed: tuple[str, ...] = ()


class LegacyBackfill:
    """把旧的员工一人一位地迁成主人；幂等，失败的导入下次重试。"""

    def __init__(self, *, identity: Deferred[IdentityStore] | IdentityStore,
                 control: Deferred[ControlPlaneStore] | ControlPlaneStore,
                 directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 accounts: Deferred[OwnerAccounts] | OwnerAccounts,
                 storage: Deferred[Storage] | Storage,
                 importables: Callable[[], Sequence[LegacyImportable]],
                 issuer: Deferred[ScopeIssuer] | ScopeIssuer,
                 clock: Callable[[], datetime]) -> None:
        """依赖都可以是组合根的 ``Deferred`` 或现成对象；``importables`` 每次回填时现取。

        ``storage`` 用来在主人名下记「某个导入器已完成」。
        """
        self._identity, self._control, self._directory = identity, control, directory
        self._accounts, self._storage, self._importables = accounts, storage, importables
        self._issuer, self._clock = issuer, clock

    async def _users(self, tenant_id: str) -> list[UserRecord]:
        """翻页读一个租户的全部员工。"""
        out: list[UserRecord] = []
        after: str | None = None
        while True:
            page = await resolve(self._identity).list_users(
                tenant_id, UserQuery(after=after, limit=PAGE_SIZE))
            out.extend(page)
            if len(page) < PAGE_SIZE:
                return out
            after = page[-1].user_id

    async def _legacy_tenants(self) -> list[str]:
        """旧租户的 id（排除主人的影子租户）。"""
        tenants = await resolve(self._control).list_tenants()
        return [t.tenant_id for t in tenants if not is_owner_id(t.tenant_id)]

    async def _create(self, user: UserRecord) -> LegacyLink | None:
        """为一名员工建主人并记对应；别处抢先记了对应则丢弃自己建的，返回 None。

        记对应失败（含被取消）也丢弃，不留没有对应的孤儿主人，原错照抛。
        """
        accounts = resolve(self._accounts)
        owner_id = await accounts.register(
            login=None, display_name=user.display_name, email=None,
            locale=DEFAULT_LOCALE, timezone=DEFAULT_TIMEZONE, method=None)
        link = LegacyLink(owner_id=owner_id, tenant_id=user.tenant_id, user_id=user.user_id)
        try:
            linked = await resolve(self._directory).link_legacy(link, self._clock())
        except BaseException:
            await accounts.discard_owner(owner_id)
            raise
        if linked:
            return link
        await accounts.discard_owner(owner_id)
        return None

    async def _import(self, link: LegacyLink) -> tuple[list[str], list[str]]:
        """只跑还没记完成的导入器；返回 ``(备注, 失败项)``，一个失败不拦其他。"""
        notes: list[str] = []
        failed: list[str] = []
        try:
            scope = await resolve(self._issuer).owner(link.owner_id)
        except OwnerInactive:
            _log.info("主人 %s 不是 active，跳过旧数据导入", link.owner_id)
            return notes, failed
        documents = resolve(self._storage).documents
        for importable in self._importables():
            label = f"{link.tenant_id}/{link.user_id}:{importable.name}"
            if await documents.get(scope, IMPORT_COLLECTION, importable.name) is not None:
                continue
            try:
                report = await importable.import_legacy(scope, link)
                async with resolve(self._storage).unit_of_work(scope) as uow:
                    await uow.documents.put(
                        scope, IMPORT_COLLECTION, importable.name,
                        {"imported": report.imported, "skipped": report.skipped,
                         "notes": list(report.notes)},
                        label=OWNER_LABEL, expected_version=None)
            except Exception:
                _log.exception("旧数据导入失败，下次回填重试：%s", label)
                failed.append(label)
                continue
            notes.extend(report.notes)
        return notes, failed

    async def run(self, mode: BackfillMode) -> BackfillReport:
        """跑一遍回填；``dry_run`` 只计数。"""
        counts = {"users": 0, "linked": 0, "to_create": 0, "created": 0}
        imports: list[str] = []
        failed: list[str] = []
        for tenant_id in await self._legacy_tenants():
            _log.info("组织玄圃候选：旧租户 %s", tenant_id)
            for user in await self._users(tenant_id):
                counts["users"] += 1
                link = await resolve(self._directory).legacy_link(user.tenant_id, user.user_id)
                if link is None:
                    if mode == "dry_run":
                        counts["to_create"] += 1
                        continue
                    link = await self._create(user)
                    if link is not None:
                        counts["to_create"] += 1
                        counts["created"] += 1
                else:
                    counts["linked"] += 1
                if link is None:  # 别处抢先记了对应
                    counts["linked"] += 1
                    link = await resolve(self._directory).legacy_link(user.tenant_id, user.user_id)
                if mode == "apply" and link is not None:
                    notes, bad = await self._import(link)
                    imports.extend(notes)
                    failed.extend(bad)
        return BackfillReport(mode=mode, users=counts["users"], already_linked=counts["linked"],
                              to_create=counts["to_create"], created=counts["created"],
                              imports=tuple(imports), failed=tuple(failed))


class LegacySessions:
    """旧登录会话兼容：旧 cookie 令牌 → 主人。"""

    def __init__(self, *, identity: Deferred[IdentityStore] | IdentityStore,
                 control: Deferred[ControlPlaneStore] | ControlPlaneStore,
                 directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 cookie_secure: bool, clock: Callable[[], datetime]) -> None:
        """``cookie_secure`` 决定旧 cookie 的名字。"""
        self._identity, self._control, self._directory = identity, control, directory
        self._secure, self._clock = cookie_secure, clock

    def cookie_name(self) -> str:
        """旧登录 cookie 的名字。"""
        return login_cookie_name(self._secure)

    async def owner_for(self, token: str) -> OwnerId | None:
        """会话有效、员工与租户都启用、有对应时给出主人；否则 None。只读。"""
        identity = resolve(self._identity)
        session = await identity.get_login_session(
            login_token_hash(token), now=self._clock().timestamp())
        if session is None:
            return None
        user = await identity.get_user(session.tenant_id, session.user_id)
        if user is None or user.status != "active":
            return None
        tenant = await resolve(self._control).get_tenant(session.tenant_id)
        if tenant is None or tenant.status != "active":
            return None
        directory = resolve(self._directory)
        link = await directory.legacy_link(session.tenant_id, session.user_id)
        if link is None:
            return None
        owner = await directory.get_owner(link.owner_id)
        # 对应指向的主人不是 active（注销中、已注销）时，旧会话不能再认出主人
        return link.owner_id if owner is not None and owner.status == "active" else None


__all__ = ["BackfillMode", "BackfillReport", "LegacyBackfill", "LegacySessions"]
