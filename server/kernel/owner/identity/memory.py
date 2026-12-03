"""身份存储的内存实现：用于测试与单机试用。进程退出即丢失。"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from server.contexts.agenda.reminders.memory import InMemoryReminderStore
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.owner.identity.memory_credentials import InMemoryCredentialStore
from server.kernel.owner.identity.models import (
    ReconcileState,
    UserUsageRecord,
    require_identity_of,
    require_page_size,
    require_reconcile_window,
    require_status_change,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from server.contexts.organization.directory.user_profiles import ProfileUpdate
    from server.kernel.owner.identity.models import (
        DesktopHandoff,
        DisabledReason,
        ExternalIdentity,
        IdentityProvider,
        LoginAttempt,
        LoginSession,
        TenantIdentityConfig,
        UserQuery,
        UserRecord,
        UserStatus,
    )
    from server.kernel.owner.tenancy import TenantRole
    from server.kernel.storage.controlplane import ControlPlaneStore


class InMemoryIdentityStore:
    """内存里的身份存储。

    所有写操作在一把锁里完成；锁内没有让出点，所以读操作不需要加锁，判断与写入也天然原子
    （取出即删、租约认领、条件更新、保住最后一名管理员）。

    租户是否存在以控制面为准（与 Postgres 实现的外键一致）：建记录前先向控制面查一次。租户平时只会
    停用；注销影子租户时才删除，顺序是控制面先删租户数据（``erase_tenant_data``）、再删本存储
    （``erase_tenant``）、最后控制面删租户行，删除期间不会再给这个租户建记录。

    与 Postgres 外键对应：本存储登记到内存控制面，控制面删租户行时若本存储里还有这个租户的数据，
    同样抛 ``ConflictError``。
    """

    def __init__(self, control_plane: ControlPlaneStore) -> None:
        """
        Args:
            control_plane: 同一部署的控制面存储，用来判断租户是否存在。
        """
        self._control_plane = control_plane
        self._lock = asyncio.Lock()
        self._users: dict[tuple[str, str], UserRecord] = {}
        self._identities: dict[tuple[str, str, str], ExternalIdentity] = {}
        self._configs: dict[tuple[str, str], TenantIdentityConfig] = {}
        self._logins: dict[str, LoginSession] = {}
        self._attempts: dict[str, LoginAttempt] = {}
        self._handoffs: dict[str, DesktopHandoff] = {}
        self._usage: dict[tuple[str, str, str], UserUsageRecord] = {}
        self._reconcile: dict[str, ReconcileState] = {}
        self.credentials = InMemoryCredentialStore(self._user_exists)
        reminders = control_plane.reminder_store
        if not isinstance(reminders, InMemoryReminderStore):
            raise TypeError("内存身份存储要求内存提醒后端")
        self._reminders = reminders
        from server.kernel.storage.controlplane.memory import InMemoryControlPlane

        self._control_holds_users: Callable[[str], bool] = lambda tenant_id: False
        if isinstance(control_plane, InMemoryControlPlane):
            control_plane.bind_tenant_holder(self._holds_tenant)
            self._control_holds_users = control_plane.holds_user_data
        reminders.bind_identity(
            lambda tenant, user: (
                (tenant, user) in self._users and self._users[(tenant, user)].status == "active"
            )
        )

    def _holds_tenant(self, tenant_id: str) -> bool:
        """本存储（含凭据）里还有没有这个租户的数据（相当于 Postgres 里指向租户行的外键）。"""
        keyed = (self._users, self._identities, self._configs, self._usage)
        by_value = (self._logins, self._attempts, self._handoffs)
        return (any(key[0] == tenant_id for table in keyed for key in table)
                or any(v.tenant_id == tenant_id for table in by_value for v in table.values())
                or tenant_id in self._reconcile or self.credentials.holds_tenant(tenant_id))

    async def erase_tenant(self, tenant_id: str) -> None:
        """先删凭据，再删本存储里这个租户的全部数据。

        控制面的子存储里还有这个租户的数据（引用着员工）时抛 ``ConflictError``，什么都不删，
        与 Postgres 的外键一致：先调控制面的 ``erase_tenant_data``。
        """
        if self._control_holds_users(tenant_id):
            raise ConflictError(f"控制面里还有租户 {tenant_id!r} 引用员工的数据：先删控制面的租户数据")
        await self.credentials.erase_tenant(tenant_id)
        async with self._lock:
            keyed: tuple[dict[Any, Any], ...] = (self._users, self._identities, self._configs,
                                                 self._usage)
            for table in keyed:
                for key in [k for k in table if k[0] == tenant_id]:
                    del table[key]
            by_value: tuple[dict[str, Any], ...] = (self._logins, self._attempts, self._handoffs)
            for table in by_value:
                for key in [k for k, v in table.items() if v.tenant_id == tenant_id]:
                    del table[key]
            self._reconcile.pop(tenant_id, None)

    async def _user_exists(self, tenant_id: str, user_id: str) -> bool:
        """员工是否存在（供自有账号存储判断，相当于 Postgres 的外键）。"""
        return (tenant_id, user_id) in self._users

    async def _require_tenant(self, tenant_id: str) -> None:
        """租户不存在则报错。"""
        if await self._control_plane.get_tenant(tenant_id) is None:
            raise NotFoundError(f"租户 {tenant_id!r} 不存在")

    # --- 用户 ---

    def _require_user(self, tenant_id: str, user_id: str) -> UserRecord:
        """取用户，不存在则报错。"""
        user = self._users.get((tenant_id, user_id))
        if user is None:
            raise NotFoundError(f"用户 {user_id!r} 不存在")
        return user

    def _require_another_admin(self, tenant_id: str, user_id: str) -> None:
        """``user_id`` 是租户里唯一一名启用的管理员时报冲突。调用方须持有锁。"""
        admins = {
            user.user_id
            for (owner, _), user in self._users.items()
            if owner == tenant_id and user.role == "tenant_admin" and user.status == "active"
        }
        if admins == {user_id}:
            raise ConflictError("这是租户里最后一名启用的管理员，不能降级或停用")

    def _store_identity(self, identity: ExternalIdentity) -> None:
        """登记外部身份：两个唯一约束都要满足。属性复制一份，调用方之后改它不影响存储。

        调用方须持有锁。
        """
        key = (identity.tenant_id, identity.provider, identity.subject)
        if key in self._identities:
            raise ConflictError("外部身份已登记")
        for existing in self._identities.values():
            if (existing.tenant_id, existing.provider, existing.user_id) == (
                identity.tenant_id,
                identity.provider,
                identity.user_id,
            ):
                raise ConflictError(f"用户在 {identity.provider} 里已有外部身份")
        self._identities[key] = replace(identity, attributes=dict(identity.attributes))

    async def create_user(
        self, user: UserRecord, *, identity: ExternalIdentity | None = None
    ) -> None:
        """新建用户，可一并建外部身份。"""
        if identity is not None:
            require_identity_of(user, identity)
        await self._require_tenant(user.tenant_id)
        async with self._lock:
            if (user.tenant_id, user.user_id) in self._users:
                raise ConflictError(f"用户 {user.user_id!r} 已存在")
            if identity is not None:
                self._store_identity(identity)
            self._users[(user.tenant_id, user.user_id)] = user

    async def get_user(self, tenant_id: str, user_id: str) -> UserRecord | None:
        """按标识取用户。"""
        return self._users.get((tenant_id, user_id))

    async def get_user_by_identity(
        self, tenant_id: str, provider: IdentityProvider, subject: str
    ) -> UserRecord | None:
        """按外部身份取用户。"""
        identity = self._identities.get((tenant_id, provider, subject))
        if identity is None:
            return None
        return self._users.get((tenant_id, identity.user_id))

    async def list_users(self, tenant_id: str, query: UserQuery) -> list[UserRecord]:
        """按条件列出用户。"""
        found = [
            user
            for (owner, _), user in self._users.items()
            if owner == tenant_id and query.matches(user)
        ]
        found.sort(key=lambda user: user.user_id)
        return found[: query.limit]

    async def count_users(self, tenant_id: str, *, status: UserStatus | None = None) -> int:
        """同步统计本租户已提交身份，不混入其他租户同名员工。"""
        return sum(user.tenant_id == tenant_id and (status is None or user.status == status)
                   for user in self._users.values())

    async def set_user_role(
        self, tenant_id: str, user_id: str, role: TenantRole, *, keep_an_admin: bool = False
    ) -> UserRecord:
        """改角色；可选地保住最后一名启用的管理员。"""
        async with self._lock:
            user = self._require_user(tenant_id, user_id)
            if keep_an_admin and role != "tenant_admin":
                self._require_another_admin(tenant_id, user_id)
            updated = replace(user, role=role)
            self._users[(tenant_id, user_id)] = updated
            return updated

    async def set_user_status(
        self,
        tenant_id: str,
        user_id: str,
        status: UserStatus,
        *,
        reason: DisabledReason | None = None,
        at: float,
        keep_an_admin: bool = False,
    ) -> bool:
        """改状态，返回是否真的变了；可选地保住最后一名启用的管理员。"""
        require_status_change(status, reason)
        async with self._lock:
            user = self._require_user(tenant_id, user_id)
            if keep_an_admin and status == "disabled":
                self._require_another_admin(tenant_id, user_id)
            if user.status == status:
                return False
            disabled = status == "disabled"
            self._users[(tenant_id, user_id)] = replace(
                user,
                status=status,
                disabled_reason=reason,
                disabled_at=at if disabled else None,
                lifecycle_epoch=user.lifecycle_epoch + 1,
            )
            if disabled:
                self._reminders.disable_user(tenant_id, user_id, at)
                from server.contexts.organization.coordination.memory import (
                    InMemoryCoordinationStore,
                )
                from server.contexts.organization.directory.events import disabled_event

                coordination = self._control_plane.coordination_store
                if not isinstance(coordination, InMemoryCoordinationStore):
                    raise TypeError('内存身份存储要求内存协调后端')
                coordination.append_identity_event(disabled_event(tenant_id, user_id, user.lifecycle_epoch + 1, at))
            return True

    async def update_user_profile(
        self,
        tenant_id: str,
        user_id: str,
        *,
        display_name: str,
        avatar_url: str | None,
        last_login_at: float | None = None,
        source: str = "local",
    ) -> UserRecord:
        """刷新显示名与头像，可选地更新登录时间。"""
        async with self._lock:
            user = self._require_user(tenant_id, user_id)
            from server.contexts.organization.coordination.memory import InMemoryCoordinationStore

            coordination = self._control_plane.coordination_store
            if not isinstance(coordination, InMemoryCoordinationStore):
                raise TypeError('内存身份存储要求内存协调后端')
            authority = coordination.profile_source(tenant_id)
            updated = replace(
                user,
                display_name=display_name if authority is None or authority == source else user.display_name,
                profile_version=user.profile_version + int(
                    ((authority is None or authority == source) and display_name != user.display_name)
                    or avatar_url != user.avatar_url),
                avatar_url=avatar_url,
                last_login_at=last_login_at if last_login_at is not None else user.last_login_at,
            )
            self._users[(tenant_id, user_id)] = updated
            return updated

    async def mark_user_unverified(self, tenant_id: str, user_id: str, *, at: float) -> bool:
        """标记查不到；已有起始时间的不动。"""
        async with self._lock:
            user = self._require_user(tenant_id, user_id)
            if user.unverified_since is not None:
                return False
            self._users[(tenant_id, user_id)] = replace(user, unverified_since=at)
            return True

    @contextmanager
    def organization_profiles(self, updates: Iterable[ProfileUpdate]) -> Iterator[None]:
        """内存协调提交的同步写集；无await切点，异常恢复所有姓名及版本。"""
        before: dict[tuple[str, str], UserRecord] = {}
        after: dict[tuple[str, str], UserRecord] = {}
        for update in updates:
            user = self._require_user(update.tenant_id, update.user_id)
            if (user.status != 'active' or user.lifecycle_epoch != update.expected_epoch
                    or user.profile_version != update.expected_version or user.display_name != update.expected_name):
                raise ConflictError('员工资料已改变，请重新预览')
            key = (update.tenant_id, update.user_id)
            before[key] = user
            after[key] = replace(user, display_name=update.display_name, profile_version=user.profile_version + 1)
        self._users.update(after)
        try:
            yield
        except BaseException:
            self._users.update(before)
            raise

    async def clear_user_unverified(self, tenant_id: str, user_id: str) -> bool:
        """清掉查不到标记。"""
        async with self._lock:
            user = self._require_user(tenant_id, user_id)
            if user.unverified_since is None:
                return False
            self._users[(tenant_id, user_id)] = replace(user, unverified_since=None)
            return True

    # --- 外部身份 ---

    async def create_external_identity(self, identity: ExternalIdentity) -> None:
        """给已有用户登记外部身份。"""
        async with self._lock:
            if (identity.tenant_id, identity.provider, identity.subject) in self._identities:
                raise ConflictError("外部身份已登记")
            self._require_user(identity.tenant_id, identity.user_id)
            self._store_identity(identity)

    async def erase_user_identities(self, tenant_id: str, user_id: str) -> int:
        """删掉一名员工的全部外部身份。"""
        async with self._lock:
            doomed = [key for key, identity in self._identities.items()
                      if key[0] == tenant_id and identity.user_id == user_id]
            for key in doomed:
                del self._identities[key]
            return len(doomed)

    async def list_external_identities(
        self,
        tenant_id: str,
        provider: IdentityProvider,
        *,
        user_id: str | None = None,
        user_status: UserStatus | None = None,
        after_subject: str | None = None,
        limit: int = 100,
    ) -> list[ExternalIdentity]:
        """列出某身份源下的外部身份。"""
        require_page_size(limit)
        found = [
            identity
            for (owner, source, subject), identity in self._identities.items()
            if owner == tenant_id
            and source == provider
            and (user_id is None or identity.user_id == user_id)
            and (after_subject is None or subject > after_subject)
            and (user_status is None or self._user_status(identity) == user_status)
        ]
        found.sort(key=lambda identity: identity.subject)
        return found[:limit]

    def _user_status(self, identity: ExternalIdentity) -> str:
        """外部身份对应用户的状态。外部身份只能挂在已有用户上，用户不会被删，所以必有。"""
        return self._users[(identity.tenant_id, identity.user_id)].status

    async def update_identity_attributes(
        self, tenant_id: str, provider: IdentityProvider, subject: str, attributes: dict[str, str]
    ) -> ExternalIdentity:
        """整体替换外部身份的属性。"""
        key = (tenant_id, provider, subject)
        async with self._lock:
            identity = self._identities.get(key)
            if identity is None:
                raise NotFoundError("外部身份不存在")
            updated = replace(identity, attributes=dict(attributes))
            self._identities[key] = updated
            return updated

    # --- 租户身份配置 ---

    async def get_identity_config(
        self, tenant_id: str, provider: IdentityProvider
    ) -> TenantIdentityConfig | None:
        """取配置。"""
        return self._configs.get((tenant_id, provider))

    async def put_identity_config(self, config: TenantIdentityConfig) -> None:
        """写入或替换配置；已绑定的企业标识保留。"""
        if config.feishu_tenant_key is not None:
            raise ValueError("feishu_tenant_key 只能经 bind_tenant_key 绑定，写配置时须为空")
        await self._require_tenant(config.tenant_id)
        key = (config.tenant_id, config.provider)
        async with self._lock:
            existing = self._configs.get(key)
            bound = existing.feishu_tenant_key if existing is not None else None
            self._configs[key] = replace(config, feishu_tenant_key=bound)

    async def bind_tenant_key(
        self, tenant_id: str, provider: IdentityProvider, tenant_key: str
    ) -> str:
        """首次绑定企业标识。"""
        async with self._lock:
            config = self._configs.get((tenant_id, provider))
            if config is None:
                raise NotFoundError(f"租户 {tenant_id!r} 没有配置 {provider}")
            if config.feishu_tenant_key is not None:
                return config.feishu_tenant_key
            self._configs[(tenant_id, provider)] = replace(config, feishu_tenant_key=tenant_key)
            return tenant_key

    async def list_identity_configs(self, provider: IdentityProvider) -> list[TenantIdentityConfig]:
        """列出配置了某身份源的全部租户的配置。"""
        found = [config for config in self._configs.values() if config.provider == provider]
        return sorted(found, key=lambda config: config.tenant_id)

    # --- 登录会话 ---

    async def complete_external_login(self, identity: ExternalIdentity, session: LoginSession, *,
                                      bind: bool, required_login_hash: str | None = None,
                                      connection_id: str | None = None, connection_version: int | None = None) -> None:
        """锁内原子完成链接和登录，任何验证失败都不留下部分身份。"""
        from server.kernel.errors import AuthenticationError

        if (identity.tenant_id,identity.user_id)!=(session.tenant_id,session.user_id):
            raise ValueError('身份与登录会话不一致')
        async with self._lock:
            company=await self._control_plane.get_tenant(identity.tenant_id)
            user=self._require_user(identity.tenant_id,identity.user_id)
            if company is None or company.status!='active' or user.status!='active':
                raise AuthenticationError('企业登录身份不可用')
            if connection_id is not None:
                async with self._control_plane.connection_store.transaction(identity.tenant_id) as state:
                    install=state.records.get(connection_id,{})
                    if install.get('status')!='active' or install.get('version')!=connection_version:
                        raise ConflictError('应用配置已变化，请重新登录')
            if bind:
                old=self._logins.get(required_login_hash or '')
                if old is None or (old.tenant_id,old.user_id)!=(identity.tenant_id,identity.user_id) or old.expires_at<=session.created_at:
                    raise AuthenticationError('绑定期间原登录已失效')
            existing=self._identities.get((identity.tenant_id,identity.provider,identity.subject))
            if existing is not None and existing.user_id!=identity.user_id:
                raise ConflictError('企业身份已绑定其他员工')
            if existing is None and not bind:
                raise AuthenticationError('企业身份尚未预配')
            if session.token_hash in self._logins:
                raise ConflictError('登录令牌冲突')
            if existing is None:
                self._store_identity(identity)
            self._logins[session.token_hash]=session
            if required_login_hash is not None:
                self._logins.pop(required_login_hash,None)

    async def create_login_session(self, session: LoginSession) -> None:
        """登记登录会话。"""
        async with self._lock:
            if session.token_hash in self._logins:
                raise ConflictError("登录令牌冲突")
            self._require_user(session.tenant_id, session.user_id)
            self._logins[session.token_hash] = session

    async def get_login_session(self, token_hash: str, *, now: float) -> LoginSession | None:
        """按令牌摘要取未过期的登录会话。"""
        session = self._logins.get(token_hash)
        if session is None or session.expires_at <= now:
            return None
        return session

    def _owned_login(self, tenant_id: str, token_hash: str) -> LoginSession | None:
        """本租户的登录会话；别的租户的按不存在处理。"""
        session = self._logins.get(token_hash)
        return session if session is not None and session.tenant_id == tenant_id else None

    async def touch_login_session(self, tenant_id: str, token_hash: str, *, at: float) -> bool:
        """刷新最近使用时间。"""
        async with self._lock:
            session = self._owned_login(tenant_id, token_hash)
            if session is None:
                return False
            self._logins[token_hash] = replace(session, last_seen_at=at)
            return True

    async def delete_login_session(self, tenant_id: str, token_hash: str) -> bool:
        """删除一个登录会话。"""
        async with self._lock:
            if self._owned_login(tenant_id, token_hash) is None:
                return False
            del self._logins[token_hash]
            return True

    async def delete_user_login_sessions(self, tenant_id: str, user_id: str) -> int:
        """删除某用户的全部登录会话。"""
        async with self._lock:
            doomed = [
                token_hash
                for token_hash, session in self._logins.items()
                if session.tenant_id == tenant_id and session.user_id == user_id
            ]
            for token_hash in doomed:
                del self._logins[token_hash]
            return len(doomed)

    # --- 登录尝试 ---

    async def create_login_attempt(self, attempt: LoginAttempt) -> None:
        """登记登录尝试。"""
        await self._require_tenant(attempt.tenant_id)
        async with self._lock:
            if attempt.state in self._attempts:
                raise ConflictError("登录尝试的 state 冲突")
            self._attempts[attempt.state] = attempt

    async def take_login_attempt(self, state: str, *, now: float) -> LoginAttempt | None:
        """取出并删除登录尝试；过期的删掉但不返回。"""
        async with self._lock:
            attempt = self._attempts.pop(state, None)
        if attempt is None or attempt.expires_at <= now:
            return None
        return attempt

    # --- 桌面接力 ---

    async def create_desktop_handoff(self, handoff: DesktopHandoff) -> None:
        """登记桌面接力；两个摘要都不能与已有记录重复。"""
        await self._require_tenant(handoff.tenant_id)
        async with self._lock:
            nonces = {item.nonce_hash for item in self._handoffs.values()}
            if handoff.cookie_hash in self._handoffs or handoff.nonce_hash in nonces:
                raise ConflictError("桌面接力记录冲突")
            self._handoffs[handoff.cookie_hash] = handoff

    async def get_desktop_handoff(self, cookie_hash: str, *, now: float) -> DesktopHandoff | None:
        """按 cookie 摘要查接力记录；过期的不返回。"""
        handoff = self._handoffs.get(cookie_hash)
        return handoff if handoff is not None and handoff.expires_at > now else None

    async def confirm_desktop_handoff(
        self, nonce_hash: str, *, now: float
    ) -> DesktopHandoff | None:
        """把未确认、未过期的记录标为已确认。"""
        async with self._lock:
            found = next(
                (item for item in self._handoffs.values() if item.nonce_hash == nonce_hash), None
            )
            if found is None or found.confirmed or found.expires_at <= now:
                return None
            confirmed = replace(found, confirmed=True)
            self._handoffs[found.cookie_hash] = confirmed
            return confirmed

    async def take_desktop_handoff(self, cookie_hash: str, *, now: float) -> DesktopHandoff | None:
        """取出并删除已确认、未过期的记录；未确认的留着。"""
        async with self._lock:
            handoff = self._handoffs.get(cookie_hash)
            if handoff is None or not handoff.confirmed:
                return None
            del self._handoffs[cookie_hash]
        return handoff if handoff.expires_at > now else None

    async def purge_expired_logins(self, now: float) -> int:
        """删除全部租户里过期的登录会话、登录尝试与桌面接力。"""
        async with self._lock:
            purged = 0
            tables: tuple[dict[str, Any], ...] = (self._logins, self._attempts, self._handoffs)
            for table in tables:
                doomed = [key for key, item in table.items() if item.expires_at <= now]
                for key in doomed:
                    del table[key]
                purged += len(doomed)
            return purged

    # --- 按用户用量 ---

    async def add_user_usage(
        self,
        tenant_id: str,
        day: str,
        user_id: str,
        *,
        input_tokens: int,
        output_tokens: int,
        total_tokens: int,
        turns: int,
    ) -> UserUsageRecord:
        """累加某人某天的用量。"""
        await self._require_tenant(tenant_id)
        key = (tenant_id, day, user_id)
        async with self._lock:
            current = self._usage.get(key, UserUsageRecord(tenant_id, day, user_id))
            updated = UserUsageRecord(
                tenant_id=tenant_id,
                day=day,
                user_id=user_id,
                input_tokens=current.input_tokens + input_tokens,
                output_tokens=current.output_tokens + output_tokens,
                total_tokens=current.total_tokens + total_tokens,
                turns=current.turns + turns,
            )
            self._usage[key] = updated
            return updated

    async def list_user_usage(
        self, tenant_id: str, *, since: str, until: str, user_id: str | None = None
    ) -> list[UserUsageRecord]:
        """列出一段日期内的按用户用量。"""
        found = [
            record
            for (owner, day, who), record in self._usage.items()
            if owner == tenant_id and since <= day <= until and user_id in (None, who)
        ]
        return sorted(found, key=lambda record: (record.day, record.user_id))

    # --- 对账租约 ---

    async def claim_reconcile(
        self, tenant_id: str, *, owner: str, now: float, interval: float, lease_seconds: float
    ) -> bool:
        """认领对账。"""
        require_reconcile_window(interval, lease_seconds)
        await self._require_tenant(tenant_id)
        async with self._lock:
            state = self._reconcile.get(tenant_id, ReconcileState(tenant_id))
            if not state.claimable(now, interval):
                return False
            self._reconcile[tenant_id] = replace(
                state, lease_owner=owner, lease_expires_at=now + lease_seconds
            )
            return True

    async def renew_reconcile(
        self, tenant_id: str, *, owner: str, now: float, lease_seconds: float
    ) -> bool:
        """原子续期仍有效且属于本持有者的租约。"""
        require_reconcile_window(0, lease_seconds)
        async with self._lock:
            state = self._reconcile.get(tenant_id)
            if state is None or state.lease_owner != owner or state.lease_expires_at <= now:
                return False
            self._reconcile[tenant_id] = replace(state, lease_expires_at=now + lease_seconds)
            return True

    async def release_reconcile(self, tenant_id: str, *, owner: str) -> bool:
        """失败释放，不更新完成时间。"""
        async with self._lock:
            state = self._reconcile.get(tenant_id)
            if state is None or state.lease_owner != owner:
                return False
            self._reconcile[tenant_id] = replace(state, lease_owner=None, lease_expires_at=0)
            return True

    async def finish_reconcile(self, tenant_id: str, *, owner: str, now: float) -> bool:
        """完成对账并放开租约。"""
        async with self._lock:
            state = self._reconcile.get(tenant_id)
            if state is None or state.lease_owner != owner:
                return False
            self._reconcile[tenant_id] = ReconcileState(tenant_id, last_run_at=now)
            return True

    async def get_reconcile_state(self, tenant_id: str) -> ReconcileState | None:
        """取对账状态。"""
        return self._reconcile.get(tenant_id)


__all__ = ["InMemoryIdentityStore"]
