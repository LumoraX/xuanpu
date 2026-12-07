"""组合模块 ``owner``：主人与账号（L1）：注册、登录、导出与注销。

接上的东西：

- 资源 ``owner.directory``：按 ``v1.core.backend`` 打开主人目录，交出 ``OwnerDirectory``；
  迁移集合 ``owner``；
- 端口：``ScopeIssuer``（真的，认目录里的主人）、``OwnerProfiles``、``OwnerBootstrap``，以及供
  ``/v2`` 路由与桌面接力取用的 ``OwnerAccounts``、``OwnerOAuth``、``ExportRunner``、``LegacySessions``
  （这四个以类本身为端口键）；
- 七条设置命令与四条查询、``OwnerExportable``；
- 工作者 ``owner.export``（导出、注销、过期清理），旧数据回填配了才起；
- Google、飞书的客户端只在配置齐时才造，停机时关掉。

依赖都经 ``require`` 拿延迟取的 ``Lazy``，再包成内核的 ``Deferred``，所以不在乎模块的先后。命令总线由组合根收尾时造（或别的线
交出），本模块不 ``require`` 它：路由在请求时才从端口里取。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, cast

from server.composition._clock import clock_of
from server.kernel.export_runner import ExportRunner
from server.kernel.gate.ports import UndoRegistry
from server.kernel.models.ports import ModelGateway
from server.kernel.notify.ports import TransactionalMail
from server.kernel.owner.accounts import AccountsSettings, OwnerAccounts
from server.kernel.owner.bootstrap import OwnerBootstrapService
from server.kernel.owner.commands import owner_commands
from server.kernel.owner.deferred import Deferred
from server.kernel.owner.directory import OwnerDirectory
from server.kernel.owner.directory_opening import open_owner_directory
from server.kernel.owner.exportable import OwnerExportable
from server.kernel.owner.google import GoogleClient
from server.kernel.owner.identity.feishu import FeishuClient
from server.kernel.owner.identity.passwords import PasswordHashing
from server.kernel.owner.identity.store import IdentityStore
from server.kernel.owner.legacy import LegacyBackfill, LegacySessions
from server.kernel.owner.legacy_identity import LegacyIdentityEraser
from server.kernel.owner.oauth import OwnerOAuth
from server.kernel.owner.ports import OwnerBootstrap, OwnerProfiles
from server.kernel.owner.profiles import DocumentOwnerProfiles
from server.kernel.owner.ratelimit import (
    FORGOT_PER_EMAIL_PER_HOUR,
    FORGOT_PER_IP_PER_HOUR,
    SIGNUPS_PER_IP_PER_HOUR,
    SlidingWindowLimit,
)
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.scope import ManagedOrgSummary, OrgAdminVerifier, OwnerId, ScopeIssuer
from server.kernel.storage.controlplane.store import ControlPlaneStore
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from datetime import datetime

    from server.composition import Composer
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.owner import OwnerSection

_log = logging.getLogger(__name__)

FEISHU_TIMEOUT_SECONDS = 10.0
"""飞书请求的总时限。"""


def _clients(section: OwnerSection, now: Callable[[], datetime]
             ) -> tuple[GoogleClient | None, FeishuClient | None, tuple[str, str] | None]:
    """按配置造第三方登录的客户端；配置不齐的不造。"""
    g, f = section.google, section.feishu
    google = None
    if g.client_id is not None and g.client_secret is not None:
        google = GoogleClient(g.client_id, g.client_secret.get_secret_value(), clock=now)
    feishu, app = None, None
    if f.app_id is not None and f.app_secret is not None:
        feishu = FeishuClient(f.open_base, f.accounts_base, timeout_seconds=FEISHU_TIMEOUT_SECONDS)
        app = (f.app_id, f.app_secret.get_secret_value())
    return google, feishu, app


def _add_backfill(composer: Composer, section: OwnerSection, backfill: LegacyBackfill) -> None:
    """旧数据回填配了才起：跑一遍，记报告。"""
    mode = section.legacy_backfill
    if mode == "off":
        return

    async def run() -> None:
        """回填一遍（幂等）并记下报告。"""
        report = await backfill.run(mode)
        _log.info("旧数据回填（%s）：旧员工 %d，已有对应 %d，待建 %d，新建 %d，失败 %d",
                  report.mode, report.users, report.already_linked, report.to_create,
                  report.created, len(report.failed))

    composer.add_worker("owner.legacy_backfill", run)


def _defer[T](composer: Composer, port_type: type[T]) -> Deferred[T]:
    """把组合根的 ``Lazy`` 端口包成内核自己的 ``Deferred``，内核因此不碰组合根的类型。"""
    lazy = composer.require(port_type)
    return Deferred(lazy.get)


class _OptionalOrgAdmins:
    """延迟取 ``OrgAdminVerifier`` 的包装：O2 没接上时谁都不是管理员、管理列表为空（失败即拒）。"""

    def __init__(self, composer: Composer) -> None:
        """记住组合根，每次调用现取端口。"""
        self._composer = composer

    def _port(self) -> OrgAdminVerifier | None:
        """当前组合根里的核验端口；没接为 ``None``。"""
        return cast("OrgAdminVerifier | None", self._composer.ports().get(OrgAdminVerifier))

    async def verify_admin(self, person_owner_id: OwnerId, org_owner_id: OwnerId) -> bool:
        """有端口则委派核验，没有一律返假。"""
        port = self._port()
        return False if port is None else await port.verify_admin(person_owner_id, org_owner_id)

    async def list_managed(self, person_owner_id: OwnerId) -> tuple[ManagedOrgSummary, ...]:
        """有端口则委派查询，没有返空元组。"""
        port = self._port()
        return () if port is None else await port.list_managed(person_owner_id)


def compose(composer: Composer) -> None:
    """接上主人线。"""
    section = cast("OwnerSection", composer.config_section("owner"))
    now = clock_of(composer)
    server = composer.server
    composer.migration_set("owner")

    @asynccontextmanager
    async def open_directory(config: ServerConfig) -> AsyncIterator[OwnerDirectory]:
        """资源打开时按配置打开主人目录。"""
        async with open_owner_directory(composer.v1.core, data_dir=config.data_dir) as d:
            yield d

    composer.add_resource("owner.directory", open_directory, provides=OwnerDirectory)
    directory = _defer(composer, OwnerDirectory)
    storage, control = _defer(composer, Storage), _defer(composer, ControlPlaneStore)
    identity, mail = _defer(composer, IdentityStore), _defer(composer, TransactionalMail)
    undo = _defer(composer, UndoRegistry)
    composer.require(ModelGateway)

    issuer = DirectoryScopeIssuer(
        directory, org_admins=_OptionalOrgAdmins(composer) if composer.v3_active() else None)
    profiles = DocumentOwnerProfiles(storage)
    settings = AccountsSettings(public_url=server.public_url or "", signup=section.signup,
                                session_ttl=timedelta(days=section.session_ttl_days))
    accounts = OwnerAccounts(
        directory=directory, storage=storage, control=control, identity=identity, mail=mail,
        issuer=issuer, hashing=PasswordHashing(), settings=settings, clock=now,
        signup_limit=SlidingWindowLimit(SIGNUPS_PER_IP_PER_HOUR, timedelta(hours=1), now),
        forgot_ip_limit=SlidingWindowLimit(FORGOT_PER_IP_PER_HOUR, timedelta(hours=1), now),
        forgot_email_limit=SlidingWindowLimit(FORGOT_PER_EMAIL_PER_HOUR, timedelta(hours=1), now))
    google, feishu, feishu_app = _clients(section, now)
    oauth = OwnerOAuth(accounts=accounts, directory=directory, issuer=issuer, storage=storage,
                       settings=settings,
                       google=google, feishu=feishu, feishu_app=feishu_app, clock=now)
    runner = ExportRunner(
        storage=storage, directory=directory, issuer=issuer, exportables=composer.exportables,
        legacy=composer.legacy_importables, control=control, identity=identity, clock=now,
        retention=timedelta(days=section.export_retention_days),
        interval=section.worker_interval_seconds)
    legacy = LegacySessions(identity=identity, control=control, directory=directory,
                            cookie_secure=server.identity.cookie_secure, clock=now)
    for port_type, impl in ((ScopeIssuer, issuer), (OwnerProfiles, profiles),
                            (OwnerBootstrap, OwnerBootstrapService(accounts, directory)),
                            (OwnerAccounts, accounts), (OwnerOAuth, oauth),
                            (ExportRunner, runner), (LegacySessions, legacy)):
        composer.provide(port_type, impl)

    commands, queries = owner_commands(accounts=accounts, profiles=profiles, undo=undo,
                                       exports=runner, directory=directory, clock=now)
    for command in commands:
        composer.register_command(command)
    for query in queries:
        composer.register_query(query)
    composer.register_exportable(OwnerExportable(directory, profiles))
    composer.register_legacy_importable(
        LegacyIdentityEraser(identity=identity, clock=now))
    composer.add_worker("owner.export", runner.run_forever)
    _add_backfill(composer, section, LegacyBackfill(
        identity=identity, control=control, directory=directory, accounts=accounts,
        storage=storage, importables=composer.legacy_importables, issuer=issuer, clock=now))
    _close_clients(composer, google, feishu)


def _close_clients(composer: Composer, google: GoogleClient | None,
                   feishu: FeishuClient | None) -> None:
    """登记一项只负责停机时关掉第三方客户端连接的资源。"""
    if google is None and feishu is None:
        return

    @asynccontextmanager
    async def hold(_: ServerConfig) -> AsyncIterator[None]:
        """停机时关连接。"""
        try:
            yield
        finally:
            for client in (google, feishu):
                if client is not None:
                    await client.aclose()

    composer.add_resource("owner.oauth_clients", hold)
