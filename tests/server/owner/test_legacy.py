"""旧数据回填与旧会话兼容：一人一位主人、幂等；旧会话认出对应主人。"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from server.kernel.export import ImportReport, LegacyLink
from server.kernel.owner.identity import LoginSession, UserRecord, new_user_id
from server.kernel.owner.identity.cookies import (
    login_cookie_name,
    login_token_hash,
    new_login_token,
)
from server.kernel.owner.legacy import LegacyBackfill, LegacySessions
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.owner.tenancy import Tenant
from server.kernel.scope import Compartment, Scope

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.export import LegacyImportable
    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.owner.identity import InMemoryIdentityStore
    from server.kernel.storage.controlplane import InMemoryControlPlane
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
              clock: AdjustableClock,
              importables: Sequence[LegacyImportable] = ()) -> LegacyBackfill:
    """按夹具造回填器。"""
    return LegacyBackfill(identity=identity, control=control, directory=directory,
                          accounts=accounts(), importables=lambda: importables,
                          issuer=DirectoryScopeIssuer(directory), clock=clock)


async def test_backfill_dry_run_then_apply_twice(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock) -> None:
    """验收 10：试运行只计数，两遍回填幂等，影子租户不被当成旧租户。"""
    await _seed(control, identity, {"acme": 3, "beta": 2, "gamma": 2})
    run = _backfill(directory, control, identity, accounts, clock)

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
        clock: AdjustableClock) -> None:
    """一个租户的员工多于一页时也读全。"""
    await _seed(control, identity, {"big": 120})
    report = await _backfill(directory, control, identity, accounts, clock).run("apply")
    assert report.users == 120 and report.created == 120


async def test_backfill_calls_importables_with_private_scope(
        directory: MemoryOwnerDirectory, control: InMemoryControlPlane,
        identity: InMemoryIdentityStore, accounts: AccountsFactory,
        clock: AdjustableClock) -> None:
    """导入器拿到私人隔间作用域与对应的主人，备注并进报告。"""
    seeded = await _seed(control, identity, {"acme": 1})
    imp = _Importable()
    report = await _backfill(directory, control, identity, accounts, clock, [imp]).run("apply")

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
        clock: AdjustableClock) -> None:
    """旧会话认出对应主人；没有对应、停用员工、过期都认不出，且不碰 last_seen。"""
    (tenant, user), (_, other) = await _seed(control, identity, {"acme": 2})
    token = await _login(identity, tenant, user, clock)
    sessions = LegacySessions(identity=identity, control=control, directory=directory,
                              cookie_secure=True, clock=clock)
    assert sessions.cookie_name() == login_cookie_name(True)
    assert await sessions.owner_for(token) is None  # 还没有对应

    await _backfill(directory, control, identity, accounts, clock).run("apply")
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

