"""旧数据回填与旧会话兼容：一人一位主人、幂等；旧会话认出对应主人。"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from server.kernel.export import ImportReport, LegacyLink
from server.kernel.owner.identity import ExternalIdentity, LoginSession, UserRecord, new_user_id
from server.kernel.owner.identity.cookies import (
    login_cookie_name,
    login_token_hash,
    new_login_token,
)
from server.kernel.owner.identity.credential_models import AccountToken, LocalCredential
from server.kernel.owner.legacy import LegacyBackfill, LegacySessions
from server.kernel.owner.legacy_identity import LegacyIdentityEraser
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.owner.tenancy import Tenant
from server.kernel.scope import Compartment, OwnerId, Scope, new_owner_id
from tests.fakes.scope import scope_for
from tests.server.owner.conftest import cheap_hashing

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from server.kernel.export import LegacyImportable
    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.owner.identity import InMemoryIdentityStore
    from server.kernel.storage.controlplane import InMemoryControlPlane
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.owner.conftest import AccountsFactory, AdjustableClock


class _Importable:
    """记下每次收到的作用域与对应的假导入。"""

    name = "fake"

    def __init__(self) -> None:
        """准备空记录。"""
        self.calls: list[tuple[Scope, LegacyLink]] = []

    async def import_legacy(self, scope: Scope, link: LegacyLink) -> ImportReport:
        """记一笔并报一条备注。"""
        self.calls.append((scope, link))
        return ImportReport(imported=1, skipped=0, notes=(f"fake:{link.user_id}",))

    async def erase_legacy(self, link: LegacyLink) -> None:
        """本测试不用。"""


async def _seed(control: InMemoryControlPlane, identity: InMemoryIdentityStore,
                counts: dict[str, int]) -> list[tuple[str, str]]:
    """建租户与员工，返回全部 ``(租户, 员工)``。"""
    out: list[tuple[str, str]] = []
    for tenant_id, n in counts.items():
        await control.create_tenant(Tenant(tenant_id=tenant_id, name=tenant_id))
        for i in range(n):
            user = UserRecord(tenant_id=tenant_id, user_id=new_user_id(),
                              display_name=f"{tenant_id}-{i}", created_at=time.time())
            await identity.create_user(user)
            out.append((tenant_id, user.user_id))
    return out


def _backfill(directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
              identity: InMemoryIdentityStore, accounts: AccountsFactory,
              clock: AdjustableClock, storage: MemoryStorage,
              importables: Sequence[LegacyImportable] = ()) -> LegacyBackfill:
    """按夹具造回填器。"""
    return LegacyBackfill(identity=identity, control=control, directory=directory,
                          accounts=accounts(), storage=storage, importables=lambda: importables,
                          issuer=DirectoryScopeIssuer(directory), clock=clock)


async def test_backfill_dry_run_then_apply_twice(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """验收 10：试运行只计数，两遍回填幂等，影子租户不被当成旧租户。"""
    await _seed(control, identity, {"acme": 3, "beta": 2, "gamma": 2})
    run = _backfill(directory, control, identity, accounts, clock, storage)

    dry = await run.run("dry_run")
    assert (dry.mode, dry.users, dry.to_create, dry.created) == ("dry_run", 7, 7, 0)
    assert await directory.legacy_count() == 0
    assert await directory.owners_with_status("active") == []

    first = await run.run("apply")
    assert (first.created, first.already_linked) == (7, 0)
    second = await run.run("apply")
    assert (second.created, second.already_linked, second.users) == (0, 7, 7)
    assert await directory.legacy_count() == 7
    assert len(await directory.owners_with_status("active")) == 7


async def test_backfill_pages_through_many_users(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """一个租户的员工多于一页时也读全。"""
    await _seed(control, identity, {"big": 120})
    report = await _backfill(directory, control, identity, accounts, clock, storage).run("apply")
    assert report.users == 120 and report.created == 120


async def test_backfill_calls_importables_with_private_scope(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """导入器拿到私人隔间作用域与对应的主人，备注并进报告。"""
    seeded = await _seed(control, identity, {"acme": 1})
    imp = _Importable()
    report = await _backfill(directory, control, identity, accounts, clock, storage, [imp]).run("apply")

    assert len(imp.calls) == 1
    scope, link = imp.calls[0]
    assert scope.compartment == Compartment.private()
    assert scope.owner_id == link.owner_id
    assert (link.tenant_id, link.user_id) == seeded[0]
    assert report.imports == (f"fake:{seeded[0][1]}",)
    owner = await directory.get_owner(link.owner_id)
    assert owner is not None


async def _login(identity: InMemoryIdentityStore, tenant_id: str, user_id: str,
                 clock: AdjustableClock) -> str:
    """给员工造一条旧登录会话，返回令牌。"""
    token, token_hash = new_login_token()
    now = clock().timestamp()
    await identity.create_login_session(LoginSession(
        token_hash=token_hash, tenant_id=tenant_id, user_id=user_id,
        created_at=now, expires_at=now + 3600, last_seen_at=now))
    return token


async def test_legacy_session_maps_to_owner(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """旧会话认出对应主人；没有对应、停用员工、过期都认不出，且不碰 last_seen。"""
    (tenant, user), (_, other) = await _seed(control, identity, {"acme": 2})
    token = await _login(identity, tenant, user, clock)
    sessions = LegacySessions(identity=identity, control=control, directory=directory,
                              cookie_secure=True, clock=clock)
    assert sessions.cookie_name() == login_cookie_name(True)
    assert await sessions.owner_for(token) is None  # 还没有对应

    await _backfill(directory, control, identity, accounts, clock, storage).run("apply")
    link = await directory.legacy_link(tenant, user)
    assert link is not None
    assert await sessions.owner_for(token) == link.owner_id
    assert await sessions.owner_for("nonsense") is None

    session = await identity.get_login_session(
        login_token_hash(token), now=clock().timestamp())
    assert session is not None and session.last_seen_at == clock().timestamp()

    await identity.set_user_status(tenant, user, "disabled", reason="admin",
                                   at=clock().timestamp())
    assert await sessions.owner_for(token) is None
    # 另一名员工的会话不受影响
    other_token = await _login(identity, tenant, other, clock)
    assert await sessions.owner_for(other_token) is not None



class _Flaky(_Importable):
    """头几次调用抛错的导入器。"""

    def __init__(self, name: str, fail_times: int) -> None:
        """``fail_times`` 次失败后恢复正常。"""
        super().__init__()
        self.name = name
        self.left = fail_times

    async def import_legacy(self, scope: Scope, link: LegacyLink) -> ImportReport:
        """还没到次数就抛错。"""
        if self.left > 0:
            self.left -= 1
            raise RuntimeError("boom")
        return await super().import_legacy(scope, link)


async def test_failed_import_retried_and_success_not_repeated(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage,
        caplog: pytest.LogCaptureFixture) -> None:
    """失败的导入记进 failed、不拦其他；下次只重跑没完成的。"""
    (tenant, user), = await _seed(control, identity, {"acme": 1})
    good, bad = _Importable(), _Flaky("flaky", 1)
    run = _backfill(directory, control, identity, accounts, clock, storage, [good, bad])
    with caplog.at_level(logging.ERROR):
        first = await run.run("apply")
    assert first.failed == (f"{tenant}/{user}:flaky",)
    assert "旧数据导入失败" in caplog.text
    assert len(good.calls) == 1 and bad.calls == []

    second = await run.run("apply")
    assert second.failed == () and second.created == 0
    assert len(good.calls) == 1 and len(bad.calls) == 1
    third = await run.run("apply")
    assert third.failed == () and len(bad.calls) == 1


class _LinkFails:
    """包一层目录：``link_legacy`` 按需抛错或返回 False。"""

    def __init__(self, inner: MemoryOwnerDirectory, *, raises: bool) -> None:
        """``raises`` 为真抛错，否则返回 False；``armed`` 关掉后透传。"""
        self._inner, self._raises, self.armed = inner, raises, True

    def __getattr__(self, name: str) -> object:
        """其余一律透传。"""
        return getattr(self._inner, name)

    async def link_legacy(self, link: LegacyLink, at: datetime) -> bool:
        """装着时失败。"""
        if not self.armed:
            return await self._inner.link_legacy(link, at)
        if self._raises:
            raise RuntimeError("link down")
        return False


async def test_link_failure_leaves_no_orphan_owner(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """记对应抛错：不留主人与影子租户；重跑恰好建一位。"""
    await _seed(control, identity, {"acme": 1})
    wrapper = _LinkFails(directory, raises=True)
    run = LegacyBackfill(identity=identity, control=control, directory=wrapper,  # type: ignore[arg-type]
                         accounts=accounts(), storage=storage, importables=lambda: (),
                         issuer=DirectoryScopeIssuer(directory), clock=clock)
    with pytest.raises(RuntimeError, match="link down"):
        await run.run("apply")
    assert await directory.owners_with_status("active") == []
    assert [t.tenant_id for t in await control.list_tenants()] == ["acme"]

    wrapper.armed = False
    again = await run.run("apply")
    assert again.created == 1
    assert len(await directory.owners_with_status("active")) == 1


async def test_link_lost_race_discards_our_owner(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """别处抢先记了对应（link 返回 False）：丢弃自己建的，按已对应计。"""
    (tenant, user), = await _seed(control, identity, {"acme": 1})
    winner = await accounts().register(login=None, display_name="w", email=None,
                                       locale="zh-CN", timezone="Asia/Shanghai", method=None)
    wrapper = _LinkFails(directory, raises=False)
    run = LegacyBackfill(identity=identity, control=control, directory=wrapper,  # type: ignore[arg-type]
                         accounts=accounts(), storage=storage, importables=lambda: (),
                         issuer=DirectoryScopeIssuer(directory), clock=clock)
    report = await run.run("apply")
    assert (report.created, report.already_linked, report.to_create) == (0, 1, 0)
    assert await directory.owners_with_status("active") == [winner]
    assert tenant and user


async def test_backfill_skips_shadow_tenants(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """控制面里的 ``own_…`` 影子租户不当旧租户。"""
    await _seed(control, identity, {"acme": 1})
    shadow = OwnerId(new_owner_id())
    await control.create_tenant(Tenant(tenant_id=shadow, name="shadow"))
    user = UserRecord(tenant_id=shadow, user_id=new_user_id(), display_name="x",
                      created_at=time.time())
    await identity.create_user(user)
    report = await _backfill(directory, control, identity, accounts, clock, storage).run("apply")
    assert report.users == 1 and report.created == 1


async def test_legacy_session_rejects_expired_and_inactive_tenant(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """旧会话过期、租户停用都认不出。"""
    (tenant, user), = await _seed(control, identity, {"acme": 1})
    await _backfill(directory, control, identity, accounts, clock, storage).run("apply")
    token = await _login(identity, tenant, user, clock)
    sessions = LegacySessions(identity=identity, control=control, directory=directory,
                              cookie_secure=False, clock=clock)
    assert await sessions.owner_for(token) is not None

    await control.update_tenant(Tenant(tenant_id=tenant, name=tenant, status="suspended"))
    assert await sessions.owner_for(token) is None
    await control.update_tenant(Tenant(tenant_id=tenant, name=tenant))
    assert await sessions.owner_for(token) is not None
    clock.advance(timedelta(hours=2))
    assert await sessions.owner_for(token) is None


async def test_erased_owner_not_resurrected_by_backfill(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """回填建的主人注销后：再回填不新建主人、不导入，旧会话也认不出主人。"""
    from tests.server.owner.test_export_runner import _runner  # 复用造 runner 的辅助

    (tenant, user), = await _seed(control, identity, {"acme": 1})
    token = await _login(identity, tenant, user, clock)
    imp = _Importable()
    run = _backfill(directory, control, identity, accounts, clock, storage, [imp])
    assert (await run.run("apply")).created == 1
    link = await directory.legacy_link(tenant, user)
    assert link is not None
    runner, issuer = _runner(storage, directory, control, identity, clock, [])
    await runner.start_erasure(await issuer.owner(link.owner_id))
    assert await runner.run_erasure(link.owner_id) is True
    erased = await directory.get_owner(link.owner_id)
    assert erased is not None and erased.status == "erased"

    again = await run.run("apply")
    assert again.created == 0
    assert len(imp.calls) == 1
    assert len(await directory.owners_with_status("active")) == 0
    sessions = LegacySessions(identity=identity, control=control, directory=directory,
                              cookie_secure=True, clock=clock)
    assert await sessions.owner_for(token) is None


async def test_erasing_migrated_owner_disables_legacy_identity(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock, storage: MemoryStorage) -> None:
    """迁来的主人被注销：旧员工停用、名字洗掉、旧会话没了、口令凭据没了，旧 cookie 认不出主人。"""
    (tenant, user), = await _seed(control, identity, {"acme": 1})
    hashing = cheap_hashing()
    old_hash = await hashing.hash("old password 123")
    now = clock().timestamp()
    await identity.credentials.create_credential(LocalCredential(
        tenant_id=tenant, user_id=user, username="zhangsan", created_at=now,
        password_hash=old_hash, password_changed_at=now))
    eraser = LegacyIdentityEraser(identity=identity, clock=clock)
    assert eraser.name == "identity"
    await _backfill(directory, control, identity, accounts, clock, storage,
                    importables=[eraser]).run("apply")
    link = await directory.legacy_link(tenant, user)
    assert link is not None
    token = await _login(identity, tenant, user, clock)
    sessions = LegacySessions(identity=identity, control=control, directory=directory,
                              cookie_secure=False, clock=clock)
    assert await sessions.owner_for(token) == link.owner_id
    assert (await hashing.verify(old_hash, "old password 123"))[0] is True

    await eraser.erase_legacy(link)
    await eraser.erase_legacy(link)  # 幂等

    gone = await identity.get_user(tenant, user)
    assert gone is not None
    assert gone.status == "disabled" and gone.display_name == "已注销"
    assert gone.avatar_url is None
    assert await identity.get_login_session(login_token_hash(token), now=now) is None
    assert await identity.credentials.get_credential(tenant, user) is None
    assert await identity.credentials.find_credential(tenant, "zhangsan") is None
    assert await sessions.owner_for(token) is None


async def test_erase_legacy_removes_identity_and_credential(
        control: InMemoryControlPlane, identity: InMemoryIdentityStore,
        clock: AdjustableClock) -> None:
    """注销后旧员工的外部身份、本地口令凭据与未兑现的设置链接一条不剩；别的员工不受牵连。"""
    await control.create_tenant(Tenant(tenant_id="acme", name="acme"))
    now = clock().timestamp()
    for user_id in ("usr_old", "usr_keep"):
        await identity.create_user(UserRecord(tenant_id="acme", user_id=user_id,
                                              display_name=user_id, created_at=now))
        await identity.create_external_identity(
            ExternalIdentity("acme", "feishu", f"on_{user_id}", user_id, {}))
        await identity.credentials.create_credential(LocalCredential(
            tenant_id="acme", user_id=user_id, username=user_id.replace("_", "-"),
            created_at=now))
        await identity.credentials.put_account_token(AccountToken(
            token_hash=f"h_{user_id}", tenant_id="acme", user_id=user_id, purpose="setup",
            created_at=now, expires_at=now + 3600, issued_by="key:admin"))
    link = LegacyLink(owner_id=new_owner_id(), tenant_id="acme", user_id="usr_old")
    eraser = LegacyIdentityEraser(identity=identity, clock=clock)

    await eraser.erase_legacy(link)
    await eraser.erase_legacy(link)  # 幂等：第二遍什么都不剩可删

    assert await identity.get_user_by_identity("acme", "feishu", "on_usr_old") is None
    assert await identity.list_external_identities("acme", "feishu", user_id="usr_old") == []
    assert await identity.credentials.get_credential("acme", "usr_old") is None
    assert await identity.credentials.get_account_token("h_usr_old", now=now) is None
    kept = await identity.get_user_by_identity("acme", "feishu", "on_usr_keep")
    assert kept is not None and kept.user_id == "usr_keep"
    assert await identity.credentials.get_credential("acme", "usr_keep") is not None
    assert await identity.credentials.get_account_token("h_usr_keep", now=now) is not None


async def test_legacy_identity_eraser_import_is_a_note_and_missing_user_is_done(
        identity: InMemoryIdentityStore, clock: AdjustableClock) -> None:
    """导入只报备注；员工已不存在时 ``erase_legacy`` 照常做完不抛。"""
    eraser = LegacyIdentityEraser(identity=identity, clock=clock)
    link = LegacyLink(owner_id=new_owner_id(), tenant_id="nope", user_id=new_user_id())
    report = await eraser.import_legacy(scope_for(link.owner_id), link)
    assert (report.imported, report.skipped, report.notes) == (0, 0, ("旧登录方式不搬",))
    await eraser.erase_legacy(link)
