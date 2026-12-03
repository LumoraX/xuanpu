"""``ExportRunner``：整包导出、失败点名、保留期、断点续删。"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal

import pytest

from server.kernel.errors import NotFoundError
from server.kernel.export import DocumentExportable, ImportReport, LegacyLink
from server.kernel.export_runner import EXPORT_COLLECTION, ExportRunner
from server.kernel.owner.domain import AuthSession, LoginMethod
from server.kernel.owner.exportable import OwnerExportable
from server.kernel.owner.profiles import ProfileStore
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.scope import OWNER_LABEL, OwnerId, OwnerInactive
from tests.fakes.export import read_package
from tests.fakes.secrets import MemorySecretVault

if TYPE_CHECKING:
    from server.kernel.export import Exportable, ExportSink, LegacyImportable
    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.owner.identity import InMemoryIdentityStore
    from server.kernel.scope import Scope
    from server.kernel.storage.controlplane import InMemoryControlPlane
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.owner.conftest import AccountsFactory, AdjustableClock


class RecordingExportable:
    """记下 ``export``/``erase`` 调用次数；``export`` 写一行。"""

    def __init__(self, name: str) -> None:
        """名字即包里的目录名。"""
        self.name = name
        self.exported = 0
        self.erased = 0

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """写一行。"""
        self.exported += 1
        sink.write_jsonl(f"{self.name}/rows", [{"n": 1}])

    async def erase(self, scope: Scope) -> None:
        """记一次。"""
        self.erased += 1


class BrokenExportable(RecordingExportable):
    """前 ``times`` 次在 ``fail_on`` 那一步抛 ``RuntimeError``。"""

    def __init__(self, name: str, fail_on: Literal["export", "erase"], times: int) -> None:
        """记下何时失败、失败几次。"""
        super().__init__(name)
        self._fail_on = fail_on
        self._left = times

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """按设定失败，否则同父类。"""
        if self._fail_on == "export" and self._left > 0:
            self._left -= 1
            raise RuntimeError("boom")
        await super().export(scope, sink)

    async def erase(self, scope: Scope) -> None:
        """按设定失败，否则同父类。"""
        if self._fail_on == "erase" and self._left > 0:
            self._left -= 1
            raise RuntimeError("boom")
        await super().erase(scope)


class VaultNamesExportable:
    """探针：模拟疏忽的一条线，把影子租户在密钥库里的密钥**名字**导出（只写名字，不写取值）。"""

    name = "vault_probe"

    def __init__(self, vault: MemorySecretVault) -> None:
        """记下密钥库。"""
        self._vault = vault

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """每个名字写一行；取值不读。"""
        names = await self._vault.names(scope.owner_id)
        sink.write_jsonl("vault_probe/names", [{"name": n} for n in names])

    async def erase(self, scope: Scope) -> None:
        """不删（本用例只看导出）。"""


class FakeLegacy:
    """记下 ``erase_legacy`` 收到的对应。"""

    name = "legacy_probe"

    def __init__(self) -> None:
        """空记录。"""
        self.erased: list[LegacyLink] = []

    async def import_legacy(self, scope: Scope, link: LegacyLink) -> ImportReport:
        """本测试不用。"""
        return ImportReport(imported=0, skipped=0, notes=())

    async def erase_legacy(self, link: LegacyLink) -> None:
        """记下。"""
        self.erased.append(link)


class Env:
    """一位主人加一个 runner 的测试环境。"""

    def __init__(self, runner: ExportRunner, owner_id: OwnerId, issuer: DirectoryScopeIssuer,
                 storage: MemoryStorage, token_hash: str) -> None:
        """打包。"""
        self.runner = runner
        self.owner_id = owner_id
        self.issuer = issuer
        self.storage = storage
        self.token_hash = token_hash

    async def scope(self) -> Scope:
        """主人本人的作用域。"""
        return await self.issuer.owner(self.owner_id)


async def _register(accounts: AccountsFactory, directory: MemoryOwnerDirectory,
                    clock: AdjustableClock, email: str = "me@example.com") -> OwnerId:
    """登记一位主人并开一条会话。"""
    login = LoginMethod(owner_id=OwnerId("own_placeholder"), kind="password", subject=email,
                        verified_at=clock.now, created_at=clock.now,
                        password_hash="$argon2id$secret", email=email)
    return await accounts().register(login=login, display_name="小明", email=email,
                                     locale="zh-CN", timezone="Asia/Shanghai",
                                     method="password")


def _runner(storage: MemoryStorage, directory: MemoryOwnerDirectory,
            control: InMemoryControlPlane, identity: InMemoryIdentityStore,
            clock: AdjustableClock, exportables: list[Any],
            legacy: list[Any] | None = None) -> tuple[ExportRunner, DirectoryScopeIssuer]:
    """按给定清单造 runner。"""
    issuer = DirectoryScopeIssuer(directory)
    items: list[Exportable] = exportables
    legs: list[LegacyImportable] = legacy or []
    runner = ExportRunner(storage=storage, directory=directory, issuer=issuer,
                          exportables=lambda: items, legacy=lambda: legs, control=control,
                          identity=identity, clock=clock, retention=timedelta(days=7),
                          interval=0.05)
    return runner, issuer


@pytest.fixture
async def env_factory(accounts: AccountsFactory, directory: MemoryOwnerDirectory,
                      clock: AdjustableClock, storage: MemoryStorage,
                      control: InMemoryControlPlane, identity: InMemoryIdentityStore):
    """造环境的工厂：给 Exportable 清单，回 ``Env``。"""
    async def make(exportables: list[Any], legacy: list[Any] | None = None,
                   email: str = "me@example.com") -> Env:
        """登记主人、开会话、造 runner。"""
        oid = await _register(accounts, directory, clock, email)
        await directory.create_session(AuthSession(
            token_hash=f"h_{oid}", owner_id=oid, client="web", created_at=clock.now,
            expires_at=clock.now + timedelta(days=30), last_seen_at=clock.now))
        runner, issuer = _runner(storage, directory, control, identity, clock, exportables,
                                 legacy)
        return Env(runner, oid, issuer, storage, f"h_{oid}")
    return make


async def _export(env: Env) -> str:
    """要并做完一次导出，回导出号。"""
    scope = await env.scope()
    export_id = await env.runner.request(scope)
    await env.runner.run_export(env.owner_id, export_id)
    return export_id


async def _doc_body(env: Env, export_id: str) -> dict[str, Any]:
    """导出文档的正文。"""
    doc = await env.storage.documents.get(await env.scope(), EXPORT_COLLECTION, export_id)
    assert doc is not None
    return doc.body


async def test_export_package_shape(env_factory: Any, directory: MemoryOwnerDirectory,
                                    storage: MemoryStorage) -> None:
    """包里有 manifest、events.jsonl、owner/profile.jsonl；manifest 恰好三项。"""
    probe = RecordingExportable("probe")
    core = DocumentExportable(storage, events=storage, inventory=storage)  # type: ignore[arg-type]
    owner = OwnerExportable(directory, ProfileStore(storage))
    env: Env = await env_factory([core, owner, probe])
    export_id = await _export(env)
    body = await _doc_body(env, export_id)
    assert body["status"] == "ready"
    pkg = read_package(await env.runner.download(await env.scope(), export_id))
    assert {"manifest.json", "events.jsonl", "owner/profile.jsonl"} <= set(pkg)
    manifest = json.loads(pkg["manifest.json"])
    assert manifest["format"] == "xuanpu.export" and manifest["version"] == 1
    assert manifest["owner_id"] == env.owner_id
    assert [e["name"] for e in manifest["exportables"]] == ["documents", "owner", "probe"]
    assert all(e["ok"] for e in manifest["exportables"])


async def test_export_contains_no_secrets(env_factory: Any, directory: MemoryOwnerDirectory,
                                          storage: MemoryStorage) -> None:
    """整包搜不到口令摘要、会话令牌与密钥取值；密钥库的检查是真的：探针确实把名字导进了包。"""
    vault = MemorySecretVault()
    core = DocumentExportable(storage, events=storage, inventory=storage)  # type: ignore[arg-type]
    env: Env = await env_factory([core, OwnerExportable(directory, ProfileStore(storage)),
                                  VaultNamesExportable(vault)])
    await vault.put(env.owner_id, "model-key", "sk-SECRET", actor="test")
    export_id = await _export(env)
    pkg = read_package(await env.runner.download(await env.scope(), export_id))
    blob = b"".join(pkg.values())
    assert b"model-key" in blob  # 探针读了影子租户的密钥库，名字进了包
    assert b"sk-SECRET" not in blob  # 取值不在包里
    assert b"$argon2id$" not in blob
    assert env.token_hash.encode() not in blob


async def test_export_failure_names_the_exportable(env_factory: Any,
                                                   storage: MemoryStorage) -> None:
    """某个 Exportable 失败：文档 failed、点名、没有存包。"""
    env: Env = await env_factory([RecordingExportable("a"),
                                  BrokenExportable("agenda", "export", 1)])
    export_id = await _export(env)
    body = await _doc_body(env, export_id)
    assert body["status"] == "failed" and body["failed_exportable"] == "agenda"
    assert body["blob"] is None
    with pytest.raises(NotFoundError):
        await env.runner.download(await env.scope(), export_id)
    assert not [i async for i in _blob_keys(env)]


async def _blob_keys(env: Env) -> Any:
    """列出这位主人对象存储里的键（经清单接口）。"""
    for stored in await env.storage.stored_blobs(await env.scope()):  # type: ignore[attr-defined]
        yield stored.ref.key


async def test_export_retention(env_factory: Any, clock: AdjustableClock) -> None:
    """超过 7 天后清理：包没了、文档 expired。"""
    env: Env = await env_factory([RecordingExportable("p")])
    export_id = await _export(env)
    assert await env.runner.purge_expired() == 0
    clock.advance(timedelta(days=7, seconds=1))
    assert await env.runner.purge_expired() == 1
    with pytest.raises(NotFoundError):
        await env.runner.download(await env.scope(), export_id)
    assert (await _doc_body(env, export_id))["status"] == "expired"


async def test_one_export_at_a_time(env_factory: Any) -> None:
    """已有排队中的导出，再要一次回同一个号。"""
    env: Env = await env_factory([RecordingExportable("p")])
    scope = await env.scope()
    first = await env.runner.request(scope)
    assert await env.runner.request(scope) == first
    assert [r["export_id"] for r in await env.runner.list_exports(scope)] == [first]


async def test_new_export_drops_previous_package(env_factory: Any, directory: MemoryOwnerDirectory,
                                                 storage: MemoryStorage) -> None:
    """第二次导出删掉第一个包，新包里没有 exports/ 下的旧包。"""
    core = DocumentExportable(storage, events=storage, inventory=storage)  # type: ignore[arg-type]
    env: Env = await env_factory([core])
    first = await _export(env)
    second = await _export(env)
    scope = await env.scope()
    with pytest.raises(NotFoundError):
        await env.runner.download(scope, first)
    pkg = read_package(await env.runner.download(scope, second))
    assert not [n for n in pkg if "exports/" in n]
    assert (await _doc_body(env, first))["status"] == "expired"


async def test_cross_owner_export_is_404(env_factory: Any, accounts: AccountsFactory,
                                         directory: MemoryOwnerDirectory,
                                         clock: AdjustableClock) -> None:
    """A 的作用域拿不到 B 的包。"""
    a: Env = await env_factory([RecordingExportable("p")])
    b: Env = await env_factory([RecordingExportable("p")], email="b@example.com")
    b_id = await _export(b)
    with pytest.raises(NotFoundError):
        await a.runner.download(await a.scope(), b_id)


async def test_erasure_calls_each_once_and_tombstones(
        env_factory: Any, directory: MemoryOwnerDirectory,
        control: InMemoryControlPlane) -> None:
    """各 Exportable 各 erase 一步加一次收尾扫，目录留墓碑，影子租户没了；重跑不报错。"""
    probes = [RecordingExportable(n) for n in ("a", "b", "c")]
    env: Env = await env_factory(probes)
    assert await control.get_tenant(env.owner_id) is not None
    await env.runner.start_erasure(await env.scope())
    assert await env.runner.run_erasure(env.owner_id) is True
    assert [p.erased for p in probes] == [2, 2, 2]  # 记录的一步 + 墓碑前的收尾扫一遍
    owner = await directory.get_owner(env.owner_id)
    assert owner is not None and owner.status == "erased"
    assert await control.get_tenant(env.owner_id) is None
    assert await env.runner.run_erasure(env.owner_id) is True
    assert [p.erased for p in probes] == [2, 2, 2]


async def test_erasure_resumes_after_failure(env_factory: Any,
                                             directory: MemoryOwnerDirectory) -> None:
    """第二步失败：第一步已标完成、主人仍 erasing；下一轮只重试失败那步。"""
    first, second = RecordingExportable("a"), BrokenExportable("b", "erase", 1)
    env: Env = await env_factory([first, second])
    await env.runner.start_erasure(await env.scope())
    assert await env.runner.run_erasure(env.owner_id) is False
    assert "exportable:a" in await directory.erasure_done(env.owner_id)
    owner = await directory.get_owner(env.owner_id)
    assert owner is not None and owner.status == "erasing"
    with pytest.raises(OwnerInactive):
        await env.issuer.owner(env.owner_id)
    assert await env.runner.run_erasure(env.owner_id) is True
    assert first.erased == 2 and second.erased == 2  # 失败那步重试，收尾扫各再一次


async def test_erasure_calls_legacy_erase(env_factory: Any, directory: MemoryOwnerDirectory,
                                          clock: AdjustableClock) -> None:
    """旧导入者的 erase_legacy 收到这位主人的对应。"""
    legacy = FakeLegacy()
    env: Env = await env_factory([RecordingExportable("p")], [legacy])
    link = LegacyLink(owner_id=env.owner_id, tenant_id="t1", user_id="u1")
    await directory.link_legacy(link, clock.now)
    await env.runner.start_erasure(await env.scope())
    assert await env.runner.run_erasure(env.owner_id) is True
    assert legacy.erased == [link]


async def test_start_erasure_kills_sessions(env_factory: Any, directory: MemoryOwnerDirectory,
                                            clock: AdjustableClock) -> None:
    """start_erasure 后会话全没了。"""
    env: Env = await env_factory([RecordingExportable("p")])
    assert await directory.session(env.token_hash, clock.now) is not None
    await env.runner.start_erasure(await env.scope())
    assert await directory.session(env.token_hash, clock.now) is None
    assert await directory.sessions(env.owner_id, clock.now) == []


async def test_concurrent_requests_make_one_export(env_factory: Any) -> None:
    """并发 5 次 request 只得一个号、只有一份导出文档。"""
    env: Env = await env_factory([RecordingExportable("p")])
    scope = await env.scope()
    ids = await asyncio.gather(*(env.runner.request(scope) for _ in range(5)))
    assert len(set(ids)) == 1
    assert len(await env.runner.list_exports(scope)) == 1


async def test_start_erasure_twice_records_one_event(env_factory: Any) -> None:
    """重复 start_erasure 只记一条 ErasureStarted。"""
    env: Env = await env_factory([RecordingExportable("p")])
    scope = await env.scope()
    await env.runner.start_erasure(scope)
    await env.runner.start_erasure(scope)
    events = await env.storage.read(scope, after_seq=0, limit=100)  # type: ignore[attr-defined]
    assert [e.type for e in events].count("owner.ErasureStarted") == 1


class LateWriter(RecordingExportable):
    """第一次 erase 时往主人名下写一份文档，模拟「documents 步之后才落下的迟到写入」。"""

    def __init__(self, name: str, storage: MemoryStorage) -> None:
        """记下往哪个存储写。"""
        super().__init__(name)
        self._storage = storage

    async def erase(self, scope: Scope) -> None:
        """第一次调用写一份迟到的文档。"""
        if self.erased == 0:
            async with self._storage.unit_of_work(scope) as uow:
                await uow.documents.put(
                    scope, "late", "x", {"v": 1}, label=OWNER_LABEL, expected_version=None)
        await super().erase(scope)


async def test_late_write_swept_before_tombstone(env_factory: Any, storage: MemoryStorage) -> None:
    """documents 步之后才写下的文档，墓碑前的收尾扫把它清掉。"""
    core = DocumentExportable(storage, events=storage, inventory=storage)  # type: ignore[arg-type]
    env: Env = await env_factory([core, LateWriter("late", storage)])
    await env.runner.start_erasure(await env.scope())
    assert await env.runner.run_erasure(env.owner_id) is True
    assert env.owner_id not in [o async for o in storage.owners()]
