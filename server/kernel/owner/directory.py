"""主人目录协议：主人、登录方式、会话、令牌、OAuth 尝试、旧对应与注销进度的存取。

三份实现（内存、SQLite、Postgres）都过同一套契约测试。所有方法异步；``take_*`` 必须原子。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

from server.kernel.errors import ConflictError

if TYPE_CHECKING:
    from datetime import datetime, timedelta

    from server.kernel.export import LegacyLink
    from server.kernel.owner.domain import (
        AuthSession,
        LoginKind,
        LoginMethod,
        OAuthAttempt,
        OneTimeToken,
        Owner,
        OwnerStatus,
        TokenPurpose,
    )
    from server.kernel.scope import OwnerId


class LoginTaken(ConflictError):
    """这个登录方式（种类加标识）已被别的主人占用。"""

    code = "login_taken"


class OwnerDirectory(Protocol):
    """主人目录。"""

    async def create_owner(self, owner: Owner, login: LoginMethod | None) -> None:
        """同一事务建主人与首个登录方式；``None`` 给旧数据迁来的主人。

        登录方式撞了抛 ``LoginTaken``；``owner_id`` 已存在抛 ``ConflictError``；两种情形都不写任何行。
        """
        ...

    async def get_owner(self, owner_id: OwnerId) -> Owner | None:
        """按 id 取主人（带 ``kind``）。"""
        ...

    async def create_organization(self, owner_id: OwnerId, *, now: datetime) -> Owner:
        """建一位组织主人：``active``、``kind="organization"``，不建登录方式，返回建好的主人。

        组织玄圃不另开口令账号（ADR 0030 第 4 条），所以没有登录方式与会话；影子租户由调用方
        （O2 的 ``OrganizationApi.create_organization``）另建，目录只管目录行。
        ``owner_id`` 已存在抛 ``ConflictError``，不写任何行。
        """
        ...

    async def set_status(self, owner_id: OwnerId, status: OwnerStatus) -> None:
        """改主人状态；主人不存在抛 ``NotFoundError``。"""
        ...

    async def owners_with_status(self, status: OwnerStatus) -> list[OwnerId]:
        """某状态的主人 id，按 id 升序。"""
        ...

    async def has_owner(self) -> bool:
        """有 ``active`` 或 ``erasing`` 的主人吗。"""
        ...

    async def delete_owner(self, owner_id: OwnerId) -> None:
        """注册补偿：删主人及其全部行。"""
        ...

    async def tombstone(self, owner_id: OwnerId, erased_at: datetime) -> None:
        """删其余表的全部行，**旧对应（``xp_owner_legacy_links``）除外**。

        主人行只留 id、``erased`` 状态与注销时间。
        旧对应只含不透明的旧租户 id 与员工 id，不含个人内容，留着它才能让旧数据回填认出
        「这位员工对应的主人已注销」而不再重建；删了就会在下一轮回填里「复活」。规范层面兼容：
        墓碑本就只保证个人内容不可恢复。

        主人不存在抛 ``NotFoundError``，不凭空造行。
        """
        ...

    async def find_login(self, kind: LoginKind, subject: str) -> LoginMethod | None:
        """按种类与标识找登录方式。"""
        ...

    async def logins(self, owner_id: OwnerId) -> list[LoginMethod]:
        """主人的登录方式，按创建时间、种类排。"""
        ...

    async def add_login(self, login: LoginMethod) -> None:
        """加登录方式；撞了抛 ``LoginTaken``，主人不存在抛 ``NotFoundError``。"""
        ...

    async def update_login(self, login: LoginMethod) -> None:
        """按 (种类, 标识) 只改验证时间与邮箱；口令摘要、失败计数、锁定时间一律不动。

        摘要与计数各有原子的专门方法（见下），免得拿着读出来的旧行整行写回、盖掉并发的改动。
        该登录方式不存在，或 ``login.owner_id`` 与库里那行的主人不同（不许把登录方式挪给别人），
        抛 ``NotFoundError``。
        """
        ...

    async def record_login_failure(self, kind: LoginKind, subject: str, *, now: datetime,
                                   threshold: int, lock_for: timedelta) -> None:
        """原子地记一次口令失败：计数加一；加到 ``threshold`` 时锁到 ``now + lock_for`` 并把计数清零。

        清零让锁定期过后重新从 0 数起（与旧 ``/v1`` 口令登录同一口径）。不碰口令摘要。
        登录方式不存在抛 ``NotFoundError``。
        """
        ...

    async def reset_login_failures(self, kind: LoginKind, subject: str) -> None:
        """清失败计数与锁定时间，别的不动；登录方式不存在抛 ``NotFoundError``。"""
        ...

    async def replace_password_hash(self, kind: LoginKind, subject: str, *, new_hash: str,
                                    expected_old: str | None) -> bool:
        """换口令摘要，返回是否真换了。

        给了 ``expected_old`` 时有条件：库里的摘要不等于它（期间被重置或改过）就不换、回 ``False``
        ——登录成功后按新参数重算摘要写回用。``None`` 时无条件换（重置、改口令用）。
        登录方式不存在回 ``False``。
        """
        ...

    async def remove_login(self, owner_id: OwnerId, kind: LoginKind, subject: str) -> bool:
        """删登录方式，返回是否真删了。"""
        ...

    async def create_session(self, s: AuthSession) -> None:
        """建会话；主人不存在抛 ``NotFoundError``。"""
        ...

    async def session(self, token_hash: str, now: datetime) -> tuple[AuthSession, Owner] | None:
        """联查会话与主人；过期的不返回。"""
        ...

    async def touch_session(self, token_hash: str, at: datetime) -> bool:
        """更新最近使用时间；确有一条会话被更新返回 ``True``，没有这条会话返回 ``False``。"""
        ...

    async def delete_session(self, token_hash: str) -> bool:
        """删一条会话，返回是否真删了。"""
        ...

    async def delete_sessions(self, owner_id: OwnerId, *, keep: str | None = None) -> int:
        """删主人的会话（可留一条），返回删了几条。"""
        ...

    async def sessions(self, owner_id: OwnerId, now: datetime) -> list[AuthSession]:
        """未过期的会话，按创建时间倒序。"""
        ...

    async def put_token(self, t: OneTimeToken) -> None:
        """存一次性令牌；带 ``owner_id`` 而主人不存在抛 ``NotFoundError``。"""
        ...

    async def take_token(
        self, token_hash: str, purpose: TokenPurpose, now: datetime,
    ) -> OneTimeToken | None:
        """原子地删并返回；过期的删掉并返回 ``None``；目的不对返回 ``None`` 且令牌保留。"""
        ...

    async def delete_tokens(
        self, *, owner_id: OwnerId | None = None, email: str | None = None,
        purpose: TokenPurpose,
    ) -> int:
        """按主人或邮箱批量删某目的的令牌，返回删了几张。

        ``owner_id`` 与 ``email`` 至少给一个，都不给抛 ``ValueError``（程序错误）；都给时取交集（AND）。
        ``email`` 由调用方先 ``normalize_email``。
        """
        ...

    async def put_attempt(self, a: OAuthAttempt) -> None:
        """存 OAuth 尝试。"""
        ...

    async def take_attempt(self, state_hash: str, now: datetime) -> OAuthAttempt | None:
        """原子地删并返回；过期返回 ``None``。"""
        ...

    async def link_legacy(self, link: LegacyLink, at: datetime) -> bool:
        """记旧对应；新建返回 ``True``，已有返回 ``False`` 且不改；主人不存在抛 ``NotFoundError``。"""
        ...

    async def legacy_link(self, tenant_id: str, user_id: str) -> LegacyLink | None:
        """按旧租户与员工找对应。"""
        ...

    async def legacy_links(self, owner_id: OwnerId) -> list[LegacyLink]:
        """主人名下的旧对应。"""
        ...

    async def legacy_count(self) -> int:
        """旧对应总数。"""
        ...

    async def erasure_done(self, owner_id: OwnerId) -> frozenset[str]:
        """注销已完成的步骤名。"""
        ...

    async def mark_erasure_step(self, owner_id: OwnerId, step: str, at: datetime) -> None:
        """标记完成一步；重复标记不报错。"""
        ...

    async def purge_expired(self, now: datetime) -> int:
        """删过期的会话、令牌、OAuth 尝试，返回总数。"""
        ...


__all__ = ["LoginTaken", "OwnerDirectory"]
