"""互联真实现契约测试：继承 ``FederationContract``，覆盖内存、SQLite 与 Postgres 三套存储。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.composition import import_event_modules
from server.kernel.federation.identity_service import VaultFederationIdentity
from server.kernel.federation.inbox import VerifiedInbox
from server.kernel.federation.membership import DocumentMembershipRegistry
from server.kernel.federation.outbox import ReliableOutbox
from server.kernel.federation.transport import LoopbackTransport
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.objectstore import LocalObjectStore
from server.kernel.storage.postgres import PostgresStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.federation_suite import FederationContract, FederationHarness
from tests.contracts.test_storage_postgres import close_env, open_env
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeScopeIssuer
from tests.fakes.secrets import MemorySecretVault

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Mapping
    from datetime import datetime
    from pathlib import Path

    from server.kernel.events.ports import EventReader
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage


def build_real_federation(
    storage: Storage,
    reader: EventReader,
    clock: Callable[[], datetime],
    *,
    persons: Mapping[str, str],
    organizations: Mapping[str, str],
    replay_window_seconds: int = 300,
) -> FederationHarness:
    """用给定存储与时钟组装一套完整的 O1 互联真实现（经 ``LoopbackTransport`` 走 JSON 序列化）。"""
    import_event_modules()
    vault = MemorySecretVault()
    profiles = FakeOwnerProfiles()
    for owner_id, name in persons.items():
        profiles.set(owner_id, display_name=name, kind="person")
    for owner_id, name in organizations.items():
        profiles.set(owner_id, display_name=name, kind="organization")
    issuer = FakeScopeIssuer(organizations=set(organizations))

    identity = VaultFederationIdentity(
        storage=lambda: storage,
        vault=lambda: vault,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
    )
    inbox = VerifiedInbox(
        storage=lambda: storage,
        identity=lambda: identity,
        issuer=lambda: issuer,
        clock=clock,
        replay_window_seconds=replay_window_seconds,
    )
    transport = LoopbackTransport(inbox.receive_raw)
    outbox = ReliableOutbox(
        storage=lambda: storage,
        identity=lambda: identity,
        transport=lambda: transport,
        issuer=lambda: issuer,
        clock=clock,
        inbox=lambda: inbox,
    )
    registry = DocumentMembershipRegistry(
        storage=lambda: storage,
        identity=lambda: identity,
        outbox=lambda: outbox,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        clock=clock,
    )

    async def received(scope: Scope) -> list[dict[str, Any]]:
        """读该主人事件日志里全部 ``federation.EnvelopeReceived`` 载荷。"""
        events = await reader.read(scope, types={"federation.EnvelopeReceived"})
        return [dict(ev.payload) for ev in events]

    return FederationHarness(
        identity=identity,
        outbox=outbox,
        inbox=inbox,
        registry=registry,
        received=received,
    )


class TestMemoryFederation(FederationContract):
    """内存存储下的 O1 真实现契约测试。"""

    def make_federation(
        self,
        clock: Callable[[], datetime],
        *,
        persons: Mapping[str, str],
        organizations: Mapping[str, str],
    ) -> FederationHarness:
        """每次新建 ``MemoryStorage`` 组装真实现。"""
        storage = MemoryStorage(clock=clock)
        return build_real_federation(
            storage, storage, clock, persons=persons, organizations=organizations,
        )


class TestSqliteFederation(FederationContract):
    """SQLite 存储下的 O1 真实现契约测试。"""

    @pytest.fixture(autouse=True)
    async def _sqlite(self, tmp_path: Path) -> AsyncIterator[None]:
        """每条用例开一个独立 SQLite 库，结束时关闭。"""
        self._storage = await SqliteStorage.open(
            tmp_path / "fed.db", blob_dir=tmp_path / "blobs",
        )
        try:
            yield
        finally:
            await self._storage.close()

    def make_federation(
        self,
        clock: Callable[[], datetime],
        *,
        persons: Mapping[str, str],
        organizations: Mapping[str, str],
    ) -> FederationHarness:
        """在当前用例的 SQLite 库上组装 O1 真实现。"""
        return build_real_federation(
            self._storage, self._storage, clock, persons=persons, organizations=organizations,
        )


class TestPostgresFederation(FederationContract):
    """Postgres（启用行级安全 RLS）存储下的 O1 真实现契约测试。"""

    @pytest.fixture(autouse=True)
    async def _pg(self, postgres_dsn: str, tmp_path: Path) -> AsyncIterator[None]:
        """每条用例建独立 schema 与受 RLS 约束的运行时角色，结束时销毁。"""
        env = await open_env(postgres_dsn)
        self._storage = await PostgresStorage.open(
            env.app, env.namespace, blobs=LocalObjectStore(tmp_path / "blobs"),
        )
        try:
            yield
        finally:
            await close_env(env)

    def make_federation(
        self,
        clock: Callable[[], datetime],
        *,
        persons: Mapping[str, str],
        organizations: Mapping[str, str],
    ) -> FederationHarness:
        """在当前用例的 Postgres（RLS）库上组装 O1 真实现。"""
        return build_real_federation(
            self._storage, self._storage, clock, persons=persons, organizations=organizations,
        )
