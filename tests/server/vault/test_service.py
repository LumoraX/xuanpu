"""资料库服务的测试：版本链、事件、删除与恢复、成果幂等、标签合并与事务失败清理。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from server.contexts.vault import events as _events  # noqa: F401 —— 登记事件类型
from server.contexts.vault.application.service import VaultService
from server.contexts.vault.domain.files import strictest
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor, Compartment, Label
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import scope_for

A = scope_for("own_a")
T = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


def _make() -> tuple[VaultService, MemoryStorage]:
    """造服务与存储。"""
    storage = MemoryStorage()
    return VaultService(storage, clock=lambda: T), storage


async def _events_of(storage: MemoryStorage, kind: str) -> list[Any]:
    """读主人 A 的某类事件。"""
    return await storage.read(A, types={kind})


async def test_store_three_times_versions_1_2_3() -> None:
    """同一文件存三次：版本 1,2,3；按版本取到各自内容。"""
    svc, _ = _make()
    r1 = await svc.store(A, "a.txt", b"one", "text/plain", label=OWNER_LABEL)
    await svc.store(A, "a.txt", b"two", "text/plain", label=OWNER_LABEL, file_id=r1.id)
    await svc.store(A, "a.txt", b"three", "text/plain", label=OWNER_LABEL, file_id=r1.id)
    assert [r.version for r in await svc.versions(A, r1.id)] == [1, 2, 3]
    assert (await svc.get(A, r1.id, version=2)).data == b"two"


async def test_restore_version_appends_copy() -> None:
    """存三版后还原版本 1 得版本 4，内容与版本 1 相同。"""
    svc, _ = _make()
    r1 = await svc.store(A, "a.txt", b"one", "text/plain", label=OWNER_LABEL)
    for body in (b"two", b"three"):
        await svc.store(A, "a.txt", body, "text/plain", label=OWNER_LABEL, file_id=r1.id)
    ref = await svc.restore_version(A, r1.id, 1)
    assert ref.version == 4
    assert (await svc.get(A, r1.id, version=4)).data == (await svc.get(A, r1.id, version=1)).data


async def test_file_versioned_event_by_actor() -> None:
    """事件的 by 取执行者种类，事件信封的 actor 也是它。"""
    svc, storage = _make()
    await svc.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    artisan = A.as_actor(Actor("artisan", "sheet"))
    await svc.store(artisan, "b", b"y", "text/plain", label=OWNER_LABEL)
    evs = await _events_of(storage, "vault.FileVersioned")
    assert [e.payload["by"] for e in evs] == ["owner", "artisan"]
    assert evs[1].actor.kind == "artisan"
    assert evs[0].payload["job_id"] is None


async def test_store_on_deleted_file_conflicts() -> None:
    """已删的文件：加版本、改名抛 ConflictError；get 抛 NotFoundError；list 不列。"""
    svc, _ = _make()
    ref = await svc.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    await svc.delete(A, ref.id)
    with pytest.raises(ConflictError):
        await svc.store(A, "a", b"y", "text/plain", label=OWNER_LABEL, file_id=ref.id)
    with pytest.raises(ConflictError):
        await svc.rename(A, ref.id, "b")
    with pytest.raises(ConflictError):
        await svc.move(A, ref.id, "m1")
    with pytest.raises(NotFoundError):
        await svc.get(A, ref.id)
    with pytest.raises(NotFoundError):
        await svc.versions(A, ref.id)
    assert await svc.list(A) == []
    assert (await svc.info(A, ref.id)).deleted_at is not None
    assert [i.ref.id for i in await svc.list_all(A, include_deleted=True)] == [ref.id]
    await svc.undelete(A, ref.id)
    assert [r.id for r in await svc.list(A)] == [ref.id]


async def test_rename_move_and_events() -> None:
    """改名、挪事项给回新的 FileRef，并各发一条 FileChanged。"""
    svc, storage = _make()
    ref = await svc.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    assert (await svc.rename(A, ref.id, "b")).name == "b"
    assert (await svc.move(A, ref.id, "m1")).id == ref.id
    assert [r.id for r in await svc.list(A, "m1")] == [ref.id]
    await svc.delete(A, ref.id)
    await svc.undelete(A, ref.id)
    changes = [e.payload["change"] for e in await _events_of(storage, "vault.FileChanged")]
    assert changes == ["renamed", "moved", "deleted", "undeleted"]


async def test_store_artifact_idempotent_per_job_and_name() -> None:
    """同 (job_id, name) 存两次只有一个版本、同一个成果 id；字段齐。"""
    svc, storage = _make()
    artisan = A.as_actor(Actor("artisan", "sheet"))
    kw: dict[str, Any] = {"label": OWNER_LABEL, "job_id": "job_1", "artisan_id": "sheet",
                          "commission_id": "com_1"}
    a1 = await svc.store_artifact(artisan, "r.xlsx", b"1", "application/x", **kw)
    a2 = await svc.store_artifact(artisan, "r.xlsx", b"2", "application/x", **kw)
    assert a1 == a2 and a1.id.startswith("art_") and a1.file_id.startswith("file_")
    got = await svc.artifact(A, a1.id)
    assert (got.job_id, got.commission_id, got.artisan_id, got.version) == (
        "job_1", "com_1", "sheet", 1)
    assert [r.version for r in got.versions] == [1]
    evs = await _events_of(storage, "vault.FileVersioned")
    assert len(evs) == 1 and evs[0].payload["job_id"] == "job_1"
    assert evs[0].commission_id == "com_1"  # 委托号走信封，舞台靠它归组
    with pytest.raises(NotFoundError):
        await svc.artifact(A, "art_nope")


async def test_label_is_strictest() -> None:
    """先 owner、再加一个 external 的版本，info 的标签是 external。"""
    svc, _ = _make()
    ref = await svc.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    await svc.store(A, "a", b"y", "text/plain", label=EXTERNAL_LABEL, file_id=ref.id)
    assert (await svc.info(A, ref.id)).label.trust == "external"


class _FailingUow:
    """提交时抛错的事务包装。"""

    def __init__(self, inner: Any) -> None:
        """包住真事务。"""
        self._inner = inner
        self.documents = inner.documents
        self.events = inner.events

    async def __aenter__(self) -> _FailingUow:
        """开始。"""
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        """回滚真事务，再抛提交失败。"""
        await self._inner.__aexit__(*exc)
        raise RuntimeError("提交失败")


class _FailingStorage:
    """让 unit_of_work 提交失败的存储包装。"""

    def __init__(self, inner: MemoryStorage) -> None:
        """包住真存储。"""
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        """其余转发。"""
        return getattr(self._inner, name)

    def unit_of_work(self, scope: Any) -> _FailingUow:
        """给会失败的事务。"""
        return _FailingUow(self._inner.unit_of_work(scope))


async def test_blob_removed_when_transaction_fails() -> None:
    """事务提交抛错：刚写的 blob 被删，异常原样抛出。"""
    storage = MemoryStorage()
    svc = VaultService(_FailingStorage(storage), clock=lambda: T)  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="提交失败"):
        await svc.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    assert await storage.stored_blobs(A) == []


async def test_purge_removes_blobs_only_after_delete() -> None:
    """未删时 purge 返回 False；删后 purge 删光 blob 与文档并发 purged 事件。"""
    storage = MemoryStorage()
    now = [T]
    svc = VaultService(storage, clock=lambda: now[0])
    ref = await svc.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    await svc.store(A, "a", b"y", "text/plain", label=OWNER_LABEL, file_id=ref.id)
    assert await svc.purge(A, ref.id) is False
    await svc.delete(A, ref.id)
    now[0] = T + timedelta(days=31)
    assert await svc.purge(A, ref.id) is True
    assert await storage.stored_blobs(A) == []
    with pytest.raises(NotFoundError):
        await svc.info(A, ref.id)
    changes = [e.payload["change"] for e in await _events_of(storage, "vault.FileChanged")]
    assert changes == ["deleted", "purged"]


def test_strictest_orders_and_rejects_mixed_compartments() -> None:
    """trust、sensitivity 各取最严；混隔间抛 ValueError。"""
    c = Compartment.private()
    got = strictest([Label(c, "verified", "private"), Label(c, "external"),
                     Label(c, "owner", "secret")])
    assert (got.trust, got.sensitivity) == ("external", "secret")
    with pytest.raises(ValueError, match="隔间"):
        strictest([Label(c, "owner"), Label(Compartment("realm", "r1"), "owner")])


class _RacingUow(_FailingUow):
    """开事务前先让「别的写者」存完一版：本事务按旧版本号改写必然撞上真实的版本冲突。"""

    def __init__(self, inner: Any, intruder: Any) -> None:
        """包住真事务；``intruder`` 是别的写者那次存的回调，只跑一次。"""
        super().__init__(inner)
        self._intruder = intruder

    async def __aenter__(self) -> _RacingUow:
        """先插队，再开事务。"""
        if self._intruder is not None:
            intruder, self._intruder = self._intruder, None
            await intruder()
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        """正常转发提交或回滚。"""
        await self._inner.__aexit__(*exc)


class _RacingStorage(_FailingStorage):
    """第一次事务前插队的存储包装。"""

    def __init__(self, inner: MemoryStorage, intruder: Any) -> None:
        """记下插队回调（只在第一次事务前跑）。"""
        super().__init__(inner)
        self._intruder = intruder

    def unit_of_work(self, scope: Any) -> _RacingUow:
        """给会插队的事务。"""
        intruder, self._intruder = self._intruder, None
        return _RacingUow(self._inner.unit_of_work(scope), intruder)


async def test_concurrent_version_conflict_keeps_both_blobs() -> None:
    """并发加版本撞上冲突重试后，两边的版本内容都读得到（blob key 各自唯一）。"""
    storage = MemoryStorage()
    real = VaultService(storage, clock=lambda: T)
    ref = await real.store(A, "a", b"one", "text/plain", label=OWNER_LABEL)

    async def intruder() -> None:
        """别的写者抢先存了版本 2。"""
        await real.store(A, "a", b"theirs", "text/plain", label=OWNER_LABEL, file_id=ref.id)

    racing = VaultService(_RacingStorage(storage, intruder),  # type: ignore[arg-type]
                          clock=lambda: T)
    mine = await racing.store(A, "a", b"mine", "text/plain", label=OWNER_LABEL, file_id=ref.id)
    assert mine.version == 3
    assert [(await real.get(A, ref.id, version=n)).data for n in (1, 2, 3)] == [
        b"one", b"theirs", b"mine"]
    assert len(await storage.stored_blobs(A)) == 3  # 败的那次 blob 已删，没有孤儿


async def test_store_artifact_concurrent_same_job_and_name_is_one() -> None:
    """并发存同一 (job_id, name)：别人先提交后，本次交回他那份，只有一个文件、一个版本。"""
    storage = MemoryStorage()
    real = VaultService(storage, clock=lambda: T)
    kw: dict[str, Any] = {"label": OWNER_LABEL, "job_id": "job_1", "artisan_id": "sheet",
                          "commission_id": "com_1"}
    holder: list[Any] = []

    async def intruder() -> None:
        """别的写者抢先存完同一份成果。"""
        holder.append(await real.store_artifact(A, "r.md", b"theirs", "text/markdown", **kw))

    racing = VaultService(_RacingStorage(storage, intruder),  # type: ignore[arg-type]
                          clock=lambda: T)
    mine = await racing.store_artifact(A, "r.md", b"mine", "text/markdown", **kw)
    assert mine.id == holder[0].id and mine == holder[0]
    assert len(await real.list_all(A)) == 1 and len(mine.versions) == 1
    assert len(await storage.stored_blobs(A)) == 1
    assert (await real.get(A, mine.file_id)).data == b"theirs"


async def test_store_artifact_gather_same_job_and_name_is_one() -> None:
    """asyncio.gather 两个同 (job_id, name) 的存：只落一个文件。"""
    import asyncio

    svc, _ = _make()
    kw: dict[str, Any] = {"label": OWNER_LABEL, "job_id": "job_1", "artisan_id": "sheet",
                          "commission_id": None}
    a, b = await asyncio.gather(
        svc.store_artifact(A, "r.md", b"1", "text/markdown", **kw),
        svc.store_artifact(A, "r.md", b"2", "text/markdown", **kw))
    assert a.id == b.id and len(await svc.list_all(A)) == 1


async def test_restore_version_on_deleted_file_conflicts() -> None:
    """已删文件还原版本抛 ConflictError。"""
    svc, _ = _make()
    ref = await svc.store(A, "a", b"x", "text/plain", label=OWNER_LABEL)
    await svc.delete(A, ref.id)
    with pytest.raises(ConflictError):
        await svc.restore_version(A, ref.id, 1)


async def test_discard_job_artifacts_purges_files_of_that_job() -> None:
    """丢掉一件派工的成果：它建的文件、成果记录与 blob 全删，发 purged；别的派工不动。"""
    svc, storage = _make()
    artisan = A.as_actor(Actor("artisan", "document"))
    kw: dict[str, Any] = {"label": OWNER_LABEL, "artisan_id": "document", "commission_id": None}
    a1 = await svc.store_artifact(artisan, "a.md", b"1", "text/markdown", job_id="job_1", **kw)
    a2 = await svc.store_artifact(artisan, "b.md", b"2", "text/markdown", job_id="job_1", **kw)
    keep = await svc.store_artifact(artisan, "c.md", b"3", "text/markdown", job_id="job_2", **kw)
    system = A.as_actor(Actor("system", "workshop.runner"))
    assert await svc.discard_job_artifacts(system, "job_1") == 2
    assert [r.id for r in await svc.list(A)] == [keep.file_id]
    for gone in (a1, a2):
        with pytest.raises(NotFoundError):
            await svc.artifact(A, gone.id)
        with pytest.raises(NotFoundError):
            await svc.info(A, gone.file_id)
    assert len(await storage.stored_blobs(A)) == 1
    purged = await _events_of(storage, "vault.FileChanged")
    assert sorted(e.payload["file_id"] for e in purged) == sorted([a1.file_id, a2.file_id])
    assert {e.payload["change"] for e in purged} == {"purged"}
    assert await svc.discard_job_artifacts(system, "job_1") == 0  # 再丢一次是空操作


async def test_discard_job_artifacts_keeps_file_owner_added_to() -> None:
    """成果文件后来被主人加过版本：文件留着（那是主人的），只删成果记录。"""
    svc, _ = _make()
    artisan = A.as_actor(Actor("artisan", "document"))
    art = await svc.store_artifact(artisan, "a.md", b"1", "text/markdown", label=OWNER_LABEL,
                                   job_id="job_1", artisan_id="document", commission_id=None)
    await svc.store(A, "a.md", b"mine", "text/markdown", label=OWNER_LABEL, file_id=art.file_id)
    assert await svc.discard_job_artifacts(A, "job_1") == 0
    assert [r.version for r in await svc.versions(A, art.file_id)] == [1, 2]
    with pytest.raises(NotFoundError):
        await svc.artifact(A, art.id)
