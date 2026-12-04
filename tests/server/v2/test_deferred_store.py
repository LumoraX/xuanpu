"""门后执行的暂存 ``DocumentDeferredStore``（W3-0 契约稿第 4.2 节，开工前收口 C21、C22、C25）。

同一套用例在内存存储与 Postgres 存储上各跑一遍（Postgres 没有时跳过，``XUANPU_TEST_REQUIRE=postgres``
时改成失败）。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import anyio
import pytest

from server.kernel.commands_deferred import (
    COLLECTION,
    KEY_COLLECTION,
    ORPHAN_AGE,
    DeferralBusy,
    DocumentDeferredStore,
)
from server.kernel.errors import ConflictError
from server.kernel.gate.ports import Origin
from server.kernel.scope import (
    EXTERNAL_LABEL,
    OWNER_LABEL,
    Actor,
    Compartment,
    OwnerId,
    Scope,
)
from server.kernel.storage.memory import MemoryStorage

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from server.kernel.commands_deferred import DeferredCommand, DeferredState
    from server.kernel.storage.ports import Storage

T = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
BUTLER = Actor("butler", "butler")
A = Scope(OwnerId("own_a"), Compartment.private(), BUTLER)
B = Scope(OwnerId("own_b"), Compartment.private(), BUTLER)
FAR = datetime(2100, 1, 1, tzinfo=UTC)
ALL_STATES: set[DeferredState] = {"provisional", "waiting", "running", "done", "failed", "unknown", "void"}


class Clock:
    """可拨的假时钟。"""

    def __init__(self) -> None:
        """从 ``T`` 开始。"""
        self.now = T

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
async def storage(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Storage]:
    """内存存储或独占 schema 的 Postgres 存储。"""
    if request.param == "memory":
        yield MemoryStorage(clock=lambda: T)
        return
    from tests.contracts.test_storage_postgres import pg_storage

    dsn: str = request.getfixturevalue("postgres_dsn")
    async with pg_storage(dsn, tmp_path / "blobs") as (pg, _env):
        yield pg


@pytest.fixture
def clock() -> Clock:
    """假时钟。"""
    return Clock()


@pytest.fixture
def store(storage: Storage, clock: Clock) -> DocumentDeferredStore:
    """被测的暂存。"""
    return DocumentDeferredStore(lambda: storage, clock=clock)


async def put(store: DocumentDeferredStore, scope: Scope = A, *, key: str | None = "k1",
              labels: tuple = (OWNER_LABEL,)) -> DeferredCommand:  # type: ignore[type-arg]
    """写一份 provisional 暂存。"""
    return await store.put_provisional(
        scope, command="demo.send", payload={"to": "老张", "text": "晚十分钟"},
        labels=labels, origin=Origin.BUTLER_DRAFTED, idempotency_key=key,
        evidence_ref="msg_1", upload_keys=("uploads/a.txt",))


async def test_provisional_attach_claim_finish(store: DocumentDeferredStore) -> None:
    """走完一遍：provisional → waiting → running → done；进终态后入参清空、命令名还在。"""
    d = await put(store)
    assert d.id.startswith("dfr_")
    assert (d.state, d.decision_id, d.actor, d.upload_keys) == (
        "provisional", None, BUTLER, ("uploads/a.txt",))
    assert (await store.get(A, d.id)) == d
    waiting = await store.attach(A, d.id, "dec_1", reason="等你定")
    assert (waiting.state, waiting.decision_id, waiting.decision_reason) == (
        "waiting", "dec_1", "等你定")
    claimed = await store.claim(A, d.id)
    assert claimed is not None and claimed.state == "running"
    assert claimed.payload == {"to": "老张", "text": "晚十分钟"}
    await store.finish(A, d.id, state="done", reason=None)
    done = await store.get(A, d.id)
    assert done is not None
    assert (done.state, done.payload, done.command) == ("done", None, "demo.send")


async def test_claim_once(store: DocumentDeferredStore) -> None:
    """同一份暂存只领得走一次；并发两个 claim 恰好一个拿到。"""
    d = await put(store)
    await store.attach(A, d.id, "dec_1")
    assert await store.claim(A, d.id) is not None
    assert await store.claim(A, d.id) is None

    e = await put(store, key="k2")
    await store.attach(A, e.id, "dec_2")
    results: list[DeferredCommand | None] = []

    async def one() -> None:
        results.append(await store.claim(A, e.id))

    async with anyio.create_task_group() as tg:
        tg.start_soon(one)
        tg.start_soon(one)
    assert sum(r is not None for r in results) == 1


async def test_claim_from_provisional_fills_decision(store: DocumentDeferredStore) -> None:
    """拍板事件先于 attach：claim 从 provisional 领走并补上判定号，随后的 attach 原样交回。"""
    d = await put(store)
    claimed = await store.claim(A, d.id, decision_id="dec_1")
    assert claimed is not None
    assert (claimed.state, claimed.decision_id) == ("running", "dec_1")
    again = await store.attach(A, d.id, "dec_1", reason="等你定")
    assert again == claimed


async def test_claim_decision_mismatch(store: DocumentDeferredStore) -> None:
    """暂存上已有判定号、claim 给的不同：抛 ConflictError，不领走。"""
    d = await put(store)
    await store.attach(A, d.id, "dec_1")
    with pytest.raises(ConflictError):
        await store.claim(A, d.id, decision_id="dec_2")
    current = await store.get(A, d.id)
    assert current is not None and current.state == "waiting"


async def test_void_from_waiting_and_provisional(store: DocumentDeferredStore) -> None:
    """void 认 provisional 与 waiting，入参清空；已 running 的交回 False。"""
    p = await put(store, key="k1")
    w = await put(store, key="k2")
    await store.attach(A, w.id, "dec_2")
    for d in (p, w):
        assert await store.void(A, d.id, reason="rejected") is True
        got = await store.get(A, d.id)
        assert got is not None
        assert (got.state, got.payload, got.reason) == ("void", None, "rejected")
    r = await put(store, key="k3")
    await store.claim(A, r.id, decision_id="dec_3")
    assert await store.void(A, r.id, reason="rejected") is False
    assert await store.void(A, "dfr_nope", reason="rejected") is False
    # 已作废的 attach 是空操作
    voided = await store.attach(A, p.id, "dec_1")
    assert voided.state == "void"


async def test_waiting_for_key(store: DocumentDeferredStore) -> None:
    """同幂等键还在等的能找到（带 attach 给的理由）；provisional 与 void 的找不到。"""
    p = await put(store, key="kp")
    assert await store.waiting_for_key(A, "kp") is None
    w = await put(store, key="kw")
    await store.attach(A, w.id, "dec_w", reason="对外发送要你点头")
    found = await store.waiting_for_key(A, "kw")
    assert found is not None
    assert (found.id, found.decision_id, found.decision_reason) == (
        w.id, "dec_w", "对外发送要你点头")
    await store.void(A, w.id, reason="withdrawn")
    assert await store.waiting_for_key(A, "kw") is None
    assert p.state == "provisional"
    assert await store.waiting_for_key(B, "kw") is None


async def test_illegal_transitions(store: DocumentDeferredStore) -> None:
    """finish 一份 waiting、drop 一份 waiting 都抛 ConflictError。"""
    d = await put(store)
    await store.attach(A, d.id, "dec_1")
    with pytest.raises(ConflictError):
        await store.finish(A, d.id, state="done", reason=None)
    with pytest.raises(ConflictError):
        await store.drop(A, d.id)
    # attach 到另一个判定号也不行
    with pytest.raises(ConflictError):
        await store.attach(A, d.id, "dec_other")


async def test_drop_provisional(store: DocumentDeferredStore) -> None:
    """drop 删掉 provisional。"""
    d = await put(store)
    await store.drop(A, d.id)
    assert await store.get(A, d.id) is None


async def test_stale(store: DocumentDeferredStore, clock: Clock) -> None:
    """建于 T 的 provisional：一小时零一秒后按孤儿算，五十九分钟时不算（截止 = 现在 − ORPHAN_AGE）。"""
    d = await put(store)
    later = T + timedelta(hours=1, seconds=1)
    clock.now = later
    found = await store.stale(A, states={"provisional"}, older_than=later - ORPHAN_AGE)
    assert [x.id for x in found] == [d.id]
    early = T + timedelta(minutes=59)
    assert await store.stale(A, states={"provisional"}, older_than=early - ORPHAN_AGE) == []
    assert await store.stale(A, states={"waiting"}, older_than=later) == []
    assert await store.stale(B, states=ALL_STATES, older_than=later) == []
    with pytest.raises(ValueError, match="时区"):
        await store.stale(A, states={"provisional"}, older_than=datetime(2026, 12, 3))  # noqa: DTZ001


async def test_isolation(store: DocumentDeferredStore) -> None:
    """主人 B 读、领、作废主人 A 的号都碰不到。"""
    d = await put(store)
    assert await store.get(B, d.id) is None
    assert await store.claim(B, d.id) is None
    assert await store.void(B, d.id, reason="rejected") is False
    current = await store.get(A, d.id)
    assert current is not None and current.state == "provisional"


async def test_label_strictest(store: DocumentDeferredStore, storage: Storage) -> None:
    """文档标签取最不可信的 trust、最严的 sensitivity；标签原样存下读回。"""
    d = await put(store, labels=(OWNER_LABEL, EXTERNAL_LABEL))
    doc = await storage.documents.get(A, COLLECTION, d.id)
    assert doc is not None
    assert doc.label.trust == "external"
    assert doc.label.compartment == A.compartment
    assert d.labels == (OWNER_LABEL, EXTERNAL_LABEL)
    got = await store.get(A, d.id)
    assert got is not None and got.labels == (OWNER_LABEL, EXTERNAL_LABEL)


async def test_document_without_compartment_raises(
        store: DocumentDeferredStore, storage: Storage) -> None:
    """新写的记下作用域的隔间；集合是第二版新建的、没有旧文档，缺 ``compartment`` 键即抛 ``KeyError``。"""
    realm = Scope(OwnerId("own_a"), Compartment("realm", "rlm_1"), BUTLER)
    fresh = await put(store, realm)
    assert (await store.get(A, fresh.id)).compartment == realm.compartment  # type: ignore[union-attr]
    broken = await put(store, key="k2")
    doc = await storage.documents.get(A, COLLECTION, broken.id)
    assert doc is not None
    body = {k: v for k, v in doc.body.items() if k != "compartment"}
    async with storage.unit_of_work(A) as uow:
        await uow.documents.put(A, COLLECTION, broken.id, body, label=doc.label,
                                expected_version=doc.version)
    with pytest.raises(KeyError):
        await store.get(A, broken.id)


async def test_same_key_live_deferral_is_busy(store: DocumentDeferredStore) -> None:
    """同一（命令、隔间、执行者、幂等键）已有没终了的暂存：再写抛 ``DeferralBusy``、带上那一份。"""
    first = await put(store)
    with pytest.raises(DeferralBusy) as busy:
        await put(store)
    assert busy.value.existing.id == first.id
    await store.attach(A, first.id, "dec_1")
    with pytest.raises(DeferralBusy) as busy:
        await put(store)
    assert busy.value.existing.state == "waiting"
    await store.claim(A, first.id)
    with pytest.raises(DeferralBusy):
        await put(store)
    assert [d.id for d in await store.stale(A, states=ALL_STATES, older_than=FAR)] == [first.id]


async def test_same_key_after_end_or_drop_writes_new(store: DocumentDeferredStore) -> None:
    """终了、作废、删掉之后同键再来：写一份新的（号是新的，旧号不复用）；别的命令或执行者不受影响。"""
    seen: set[str] = set()
    d = await put(store)
    seen.add(d.id)
    await store.claim(A, d.id, decision_id="dec_1")
    await store.finish(A, d.id, state="done", reason=None)
    d = await put(store)
    seen.add(d.id)
    await store.void(A, d.id, reason="rejected")
    d = await put(store)
    seen.add(d.id)
    await store.drop(A, d.id)
    d = await put(store)
    seen.add(d.id)
    assert len(seen) == 4
    other_actor = A.as_actor(Actor("artisan", "art_1"))
    assert (await put(store, other_actor)).id not in seen
    other_command = await store.put_provisional(
        A, command="demo.other", payload={}, labels=(), origin=Origin.BUTLER_DRAFTED,
        idempotency_key="k1", evidence_ref=None)
    assert other_command.id not in seen


async def test_same_key_orphan_provisional_does_not_block(
        store: DocumentDeferredStore, clock: Clock) -> None:
    """超过 ``ORPHAN_AGE`` 的 ``provisional`` 是孤儿：同一件事能再写一份新的。"""
    orphan = await put(store)
    clock.now = T + ORPHAN_AGE + timedelta(seconds=1)
    fresh = await put(store)
    assert fresh.id != orphan.id


async def test_same_key_concurrent_put_one_wins(store: DocumentDeferredStore) -> None:
    """同一件事并发写两份：恰好一份写成，另一个抛 ``DeferralBusy``。"""
    results: list[DeferredCommand | DeferralBusy] = []

    async def one() -> None:
        try:
            results.append(await put(store))
        except DeferralBusy as exc:
            results.append(exc)

    async with anyio.create_task_group() as tg:
        tg.start_soon(one)
        tg.start_soon(one)
    assert sum(isinstance(r, DeferralBusy) for r in results) == 1
    assert len(await store.stale(A, states=ALL_STATES, older_than=FAR)) == 1


async def test_realm_label_kept_by_private_scope_writes(
        store: DocumentDeferredStore, storage: Storage) -> None:
    """组织隔间的暂存经私人作用域挂判定、领走、记终态、作废：文档标签的隔间不变。"""
    realm = Scope(OwnerId("own_a"), Compartment("realm", "rlm_1"), BUTLER)
    first = await put(store, realm, key="k1")
    second = await put(store, realm, key="k2")
    await store.attach(A, first.id, "dec_1")
    await store.claim(A, first.id)
    await store.finish(A, first.id, state="done", reason=None)
    await store.void(A, second.id, reason="withdrawn")
    for d in (first, second):
        doc = await storage.documents.get(A, COLLECTION, d.id)
        assert doc is not None and doc.label.compartment == realm.compartment


async def _slots(storage: Storage) -> list[str]:
    """主人 A 名下的占位号。"""
    page = await storage.documents.query(A, KEY_COLLECTION, limit=100)
    return [doc.body["deferral_id"] for doc in page.items]


async def test_prune_keys_drops_slots_of_ended_or_missing(
        store: DocumentDeferredStore, storage: Storage) -> None:
    """清占位：指向已终了、已作废、已删掉的暂存的占位删掉；还没终了的留着；交回删了几个。"""
    done = await put(store, key="k_done")
    await store.claim(A, done.id, decision_id="dec_1")
    await store.finish(A, done.id, state="done", reason=None)
    voided = await put(store, key="k_void")
    await store.void(A, voided.id, reason="rejected")
    dropped = await put(store, key="k_drop")
    await store.drop(A, dropped.id)
    live = await put(store, key="k_live")
    await store.attach(A, live.id, "dec_2")
    await put(store, key=None)
    assert sorted(await _slots(storage)) == sorted([done.id, voided.id, dropped.id, live.id])
    assert await store.prune_keys(A) == 3
    assert await _slots(storage) == [live.id]
    assert await store.prune_keys(A) == 0
    assert await store.prune_keys(B) == 0
    # 删了占位之后同键照常能写新的
    assert (await put(store, key="k_done")).id != done.id
