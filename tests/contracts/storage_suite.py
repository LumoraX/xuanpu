"""存储端口的契约测试主体：内存、SQLite、Postgres 三份实现共用。

子类只实现 ``make_storage``；可选覆盖 ``close_storage``（每条用例结束后收尾，如关连接、删临时库）。
存储同时要实现 ``EventReader``（``read``），事件用例经它读。用例里的事件类型 ``test.Happened``、
``test.Linked`` 在 ``tests.fakes.events`` 登记。本类名不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from server.kernel.events.registry import UnknownEventType
from server.kernel.scope import OWNER_LABEL, OwnerId
from server.kernel.storage.ports import BlobRef, NotFound, VersionConflict
from tests.contracts.storage_values_suite import StorageValueCases
from tests.fakes import events as _registered_test_events  # noqa: F401 —— 导入即登记测试事件
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import EventReader
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage

A = scope_for("own_a")
B = scope_for("own_b")


class _Boom(Exception):  # noqa: N818 —— 测试私用，只为让事务回滚
    """用例里故意抛的异常，让事务回滚；不用 RuntimeError（事务外写入抛的是它）。"""


async def put(storage: Storage, scope: Scope, collection: str, id: str, body: dict[str, Any],
              *, expected_version: int | None = None) -> Document:
    """在一个事务里写一条文档并提交，返回写入后的文档。"""
    async with storage.unit_of_work(scope) as uow:
        return await uow.documents.put(scope, collection, id, body, label=OWNER_LABEL,
                                       expected_version=expected_version)


async def commit_one_event(storage: Storage, scope: Scope, type: str = "test.Happened") -> None:
    """提交一个只含一条事件的事务。"""
    async with storage.unit_of_work(scope) as uow:
        uow.events.append(type, {}, label=OWNER_LABEL)


async def ids_of(storage: Storage, scope: Scope, collection: str, **kw: Any) -> list[str]:
    """查询一页并只取 id。"""
    page = await storage.documents.query(scope, collection, **kw)
    return [doc.id for doc in page.items]


class StorageContract(StorageValueCases):
    """存储端口的契约：子类实现 ``make_storage``，必要时覆盖 ``close_storage``。

    关于 JSON 值的两条（约定 5、10）在 ``StorageValueCases``（``storage_values_suite.py``）里。
    """

    async def make_storage(self) -> Storage:
        """造一个空的存储实例。"""
        raise NotImplementedError

    async def close_storage(self, storage: Storage) -> None:
        """每条用例结束后收尾；默认什么都不做。"""

    async def new_storage(self) -> Storage:
        """造一个存储并登记，用例结束时交给 ``close_storage``。"""
        storage = await self.make_storage()
        self._storages.append(storage)
        return storage

    @pytest.fixture(autouse=True)
    async def _close_storages(self) -> AsyncIterator[None]:
        """每条用例结束后逐个收尾本用例造的存储。"""
        self._storages: list[Storage] = []
        yield
        for storage in self._storages:
            await self.close_storage(storage)

    async def read_events(self, storage: Storage, scope: Scope, **kw: Any) -> list[EventEnvelope]:
        """经存储实现的 ``EventReader.read`` 读某主人的事件。"""
        reader: EventReader = storage  # type: ignore[assignment]
        return await reader.read(scope, **kw)

    # ---- 主人隔离 ----

    async def test_owner_b_cannot_read_owner_a_by_id(self) -> None:
        """主人 A 写、主人 B 读不到、按 id 也读不到、删也删不着。"""
        storage = await self.new_storage()
        doc = await put(storage, A, "agenda.todo", "t1", {"title": "x"})
        assert await storage.documents.get(B, "agenda.todo", "t1") is None
        assert (await storage.documents.query(B, "agenda.todo", where={"id": "t1"})).items == []
        with pytest.raises(NotFound):
            async with storage.unit_of_work(B) as uow:
                await uow.documents.delete(B, "agenda.todo", "t1", expected_version=doc.version)
        assert await storage.documents.get(A, "agenda.todo", "t1") is not None

    async def test_same_id_for_two_owners_is_independent(self) -> None:
        """A、B 用同一个集合与 id 各建各的：B 新建成功（版本 1），A 的不受影响。

        唯一键漏了 owner_id 的实现会在这里撞唯一约束，从而泄露「别人有这个 id」。
        """
        storage = await self.new_storage()
        await put(storage, A, "c", "x", {"who": "a"})
        await put(storage, A, "c", "x", {"who": "a2"}, expected_version=1)
        doc_b = await put(storage, B, "c", "x", {"who": "b"})
        assert doc_b.version == 1
        got_a = await storage.documents.get(A, "c", "x")
        assert got_a is not None
        assert (got_a.version, got_a.body) == (2, {"who": "a2"})
        got_b = await storage.documents.get(B, "c", "x")
        assert got_b is not None
        assert (got_b.version, got_b.body) == (1, {"who": "b"})

    async def test_other_owner_version_is_not_found_not_conflict(self) -> None:
        """B 拿 A 的 id 与版本去改：抛 NotFound，而不是 VersionConflict（不泄露存在与否）。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "x", {"who": "a"})
        with pytest.raises(NotFound):
            await put(storage, B, "c", "x", {"who": "b"}, expected_version=1)
        got = await storage.documents.get(A, "c", "x")
        assert got is not None
        assert got.body == {"who": "a"}

    async def test_same_index_id_for_two_owners_is_independent(self) -> None:
        """B 在同一命名空间用同一个 id 建索引：A 的命中不变。"""
        storage = await self.new_storage()
        await storage.index.upsert(A, "memory", "m1", "季度预算复盘", fields={"who": "a"})
        await storage.index.upsert(B, "memory", "m1", "周末去爬山", fields={"who": "b"})
        [hit] = await storage.index.search(A, "memory", "预算")
        assert (hit.id, hit.fields) == ("m1", {"who": "a"})
        assert await storage.index.search(A, "memory", "爬山") == []
        assert await storage.index.search(B, "memory", "预算") == []

    async def test_same_blob_key_for_two_owners_is_independent(self) -> None:
        """A、B 用同一个 key 各存各的；B 删自己的不影响 A。"""
        storage = await self.new_storage()
        ref_a = await storage.blobs.put(A, "k", b"aaa", content_type="text/plain",
                                        label=OWNER_LABEL)
        ref_b = await storage.blobs.put(B, "k", b"bb", content_type="text/plain",
                                        label=OWNER_LABEL)
        assert await storage.blobs.get(A, ref_a) == b"aaa"
        assert await storage.blobs.get(B, ref_b) == b"bb"
        await storage.blobs.delete(B, ref_b)
        assert await storage.blobs.get(A, ref_a) == b"aaa"

    async def test_unit_of_work_rejects_other_owner_scope(self) -> None:
        """事务开给 A，就不能拿 B 的作用域在里面写。"""
        storage = await self.new_storage()
        with pytest.raises(ValueError, match="作用域"):
            async with storage.unit_of_work(A) as uow:
                await uow.documents.put(B, "c", "x", {}, label=OWNER_LABEL, expected_version=None)

    # ---- 版本与写入 ----

    async def test_put_returns_document_with_version_one(self) -> None:
        """新建的文档版本从 1 开始，读回来内容一致。"""
        storage = await self.new_storage()
        doc = await put(storage, A, "agenda.todo", "t1", {"title": "买菜", "n": 1})
        assert (doc.collection, doc.id, doc.version) == ("agenda.todo", "t1", 1)
        got = await storage.documents.get(A, "agenda.todo", "t1")
        assert got is not None
        assert got.body == {"title": "买菜", "n": 1}
        assert got.version == 1
        assert got.label == OWNER_LABEL

    async def test_new_put_conflicts_when_exists(self) -> None:
        """expected_version=None 表示新建；已存在时抛 VersionConflict。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "x", {})
        with pytest.raises(VersionConflict):
            await put(storage, A, "c", "x", {})

    async def test_stale_version_conflicts(self) -> None:
        """写成版本 2 后再用版本 1 去写，抛 VersionConflict。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "x", {"v": 1})
        doc2 = await put(storage, A, "c", "x", {"v": 2}, expected_version=1)
        assert doc2.version == 2
        with pytest.raises(VersionConflict):
            await put(storage, A, "c", "x", {"v": 3}, expected_version=1)
        got = await storage.documents.get(A, "c", "x")
        assert got is not None
        assert got.body == {"v": 2}

    async def test_put_with_version_on_missing_is_not_found(self) -> None:
        """带版本号去改一条不存在的文档：抛 NotFound。"""
        storage = await self.new_storage()
        with pytest.raises(NotFound):
            await put(storage, A, "c", "nope", {}, expected_version=1)

    async def test_delete_is_real_and_checks_version(self) -> None:
        """删除要对版本；删掉后读不到；同 id 可以重新从版本 1 建。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "x", {})
        with pytest.raises(VersionConflict):
            async with storage.unit_of_work(A) as uow:
                await uow.documents.delete(A, "c", "x", expected_version=7)
        async with storage.unit_of_work(A) as uow:
            await uow.documents.delete(A, "c", "x", expected_version=1)
        assert await storage.documents.get(A, "c", "x") is None
        assert (await put(storage, A, "c", "x", {})).version == 1

    async def test_concurrent_writers_one_wins(self) -> None:
        """两个事务拿同一个版本去改：恰好一个成功，另一个 VersionConflict。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "x", {"v": 1})
        results = await asyncio.gather(
            put(storage, A, "c", "x", {"v": "a"}, expected_version=1),
            put(storage, A, "c", "x", {"v": "b"}, expected_version=1),
            return_exceptions=True,
        )
        conflicts = [r for r in results if isinstance(r, VersionConflict)]
        assert len(conflicts) == 1
        got = await storage.documents.get(A, "c", "x")
        assert got is not None
        assert got.version == 2

    async def test_interleaved_read_modify_write_loses_no_update(self) -> None:
        """20 个并发任务各自读计数、让出、写 n+1、再让出后提交，冲突就重试：最后 n == 20、版本 21。

        不论实现是把事务串行（SQLite 的 BEGIN IMMEDIATE）还是乐观地发现冲突，都不能丢更新；
        这里只断言结果，不断言冲突了几次。
        """
        storage = await self.new_storage()
        await put(storage, A, "c", "counter", {"n": 0})

        async def bump() -> None:
            """读、让出、写；冲突重试，有上限以免死循环。"""
            for _ in range(200):
                try:
                    async with storage.unit_of_work(A) as uow:
                        doc = await uow.documents.get(A, "c", "counter")
                        assert doc is not None
                        await asyncio.sleep(0)
                        await uow.documents.put(A, "c", "counter", {"n": doc.body["n"] + 1},
                                                label=OWNER_LABEL, expected_version=doc.version)
                        await asyncio.sleep(0)  # 写完到提交之间也让出：考的是提交时的复核
                    return
                except VersionConflict:
                    continue
            raise AssertionError("重试 200 次仍冲突")

        await asyncio.gather(*(bump() for _ in range(20)))
        got = await storage.documents.get(A, "c", "counter")
        assert got is not None
        assert (got.body, got.version) == ({"n": 20}, 21)

    async def test_writes_outside_unit_of_work_are_rejected(self) -> None:
        """``storage.documents`` 只读：直接写抛错，不悄悄放行。"""
        storage = await self.new_storage()
        with pytest.raises(RuntimeError, match="unit_of_work"):
            await storage.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
        await put(storage, A, "c", "x", {})
        with pytest.raises(RuntimeError, match="unit_of_work"):
            await storage.documents.delete(A, "c", "x", expected_version=1)

    async def test_returned_body_is_a_copy(self) -> None:
        """改读出来的 body 不影响存着的文档。"""
        storage = await self.new_storage()
        doc = await put(storage, A, "c", "x", {"tags": ["a"]})
        doc.body["tags"].append("b")
        got = await storage.documents.get(A, "c", "x")
        assert got is not None
        assert got.body == {"tags": ["a"]}

    # ---- 事务 ----

    async def test_reads_inside_unit_of_work_see_own_writes_only(self) -> None:
        """事务里读得到自己没提交的写；事务外在提交前读不到。"""
        storage = await self.new_storage()
        async with storage.unit_of_work(A) as uow:
            await uow.documents.put(A, "c", "x", {"k": 1}, label=OWNER_LABEL,
                                    expected_version=None)
            inner = await uow.documents.get(A, "c", "x")
            assert inner is not None
            assert inner.body == {"k": 1}
            assert [d.id for d in (await uow.documents.query(A, "c")).items] == ["x"]
            assert await storage.documents.get(A, "c", "x") is None
        assert await storage.documents.get(A, "c", "x") is not None

    async def test_rollback_drops_documents_and_events(self) -> None:
        """事务里抛异常：文档与事件一起作废。"""
        storage = await self.new_storage()
        with pytest.raises(_Boom):
            async with storage.unit_of_work(A) as uow:
                await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
                uow.events.append("test.Happened", {}, label=OWNER_LABEL)
                raise _Boom
        assert await storage.documents.get(A, "c", "x") is None
        assert await self.read_events(storage, A) == []

    # ---- 事件 ----

    async def test_event_envelope_fields(self) -> None:
        """提交后的事件带主人、seq、执行者、标签与关联 id。"""
        storage = await self.new_storage()
        async with storage.unit_of_work(A) as uow:
            uow.events.append("test.Linked", {"todo_id": "t1"}, label=OWNER_LABEL,
                              commission_id="com_1", causation_id="evt_0")
        [event] = await self.read_events(storage, A)
        assert event.owner_id == A.owner_id
        assert event.seq == 1
        assert event.type == "test.Linked"
        assert event.actor == A.actor
        assert event.label == OWNER_LABEL
        assert (event.commission_id, event.causation_id) == ("com_1", "evt_0")
        assert event.payload == {"todo_id": "t1"}
        assert event.event_id
        assert event.at.tzinfo is not None

    @pytest.mark.parametrize("bad", ["Happened", "test.happened", "Test.Happened", "a.b.C", ""])
    async def test_append_rejects_malformed_type(self, bad: str) -> None:
        """事件名必须形如 ``<上下文>.<事件名>``。"""
        storage = await self.new_storage()
        with pytest.raises(ValueError, match="事件"):
            async with storage.unit_of_work(A) as uow:
                uow.events.append(bad, {}, label=OWNER_LABEL)

    async def test_unregistered_type_rejected(self) -> None:
        """没登记的类型抛 ``UnknownEventType``，整个事务回滚（同事务的文档也不落）。"""
        storage = await self.new_storage()
        with pytest.raises(UnknownEventType, match="nope.X"):
            async with storage.unit_of_work(A) as uow:
                await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
                uow.events.append("nope.X", {}, label=OWNER_LABEL)
        assert await storage.documents.get(A, "c", "x") is None
        assert await self.read_events(storage, A) == []

    @pytest.mark.parametrize("payload", [{}, {"todo_id": 3}, {"todo_id": "t", "extra": 1}])
    async def test_payload_validated(self, payload: dict[str, Any]) -> None:
        """payload 不合登记的模型（缺字段、类型不对、多字段）→ ``ValidationError``，事务回滚。"""
        storage = await self.new_storage()
        with pytest.raises(ValidationError):
            async with storage.unit_of_work(A) as uow:
                await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
                uow.events.append("test.Linked", payload, label=OWNER_LABEL)
        assert await storage.documents.get(A, "c", "x") is None
        assert await self.read_events(storage, A) == []

    async def test_payload_stored_as_model_json(self) -> None:
        """落库的是模型的 JSON 形状：缺省值补上，宽松类型按模型规整。"""
        storage = await self.new_storage()
        async with storage.unit_of_work(A) as uow:
            uow.events.append("test.Happened", {}, label=OWNER_LABEL)
            uow.events.append("test.Happened", {"k": "7"}, label=OWNER_LABEL)
        assert [e.payload for e in await self.read_events(storage, A)] == [{"k": 0}, {"k": 7}]

    async def test_read_filters_by_types(self) -> None:
        """``types`` 只要列出的类型；空集合什么都不要；直接传字符串抛 ``TypeError``。"""
        storage = await self.new_storage()
        async with storage.unit_of_work(A) as uow:
            uow.events.append("test.Happened", {}, label=OWNER_LABEL)
            uow.events.append("test.Linked", {"todo_id": "t"}, label=OWNER_LABEL)
            uow.events.append("test.Happened", {"k": 1}, label=OWNER_LABEL)
        linked = await self.read_events(storage, A, types=["test.Linked"])
        assert [(e.seq, e.type) for e in linked] == [(2, "test.Linked")]
        both = await self.read_events(storage, A, types={"test.Linked", "test.Happened"})
        assert [e.seq for e in both] == [1, 2, 3]
        assert await self.read_events(storage, A, types=()) == []
        with pytest.raises(TypeError, match="types"):
            await self.read_events(storage, A, types="test.Linked")
        with pytest.raises(TypeError, match="types"):
            await self.read_events(storage, A, types=[1])

    async def test_owner_b_never_reads_owner_a_events(self) -> None:
        """A 的事件，B 怎么读都读不到（不论 after_seq、types）。"""
        storage = await self.new_storage()
        await commit_one_event(storage, A)
        await commit_one_event(storage, A)
        assert await self.read_events(storage, B) == []
        assert await self.read_events(storage, B, types=["test.Happened"]) == []
        await commit_one_event(storage, B)
        [event] = await self.read_events(storage, B)
        assert (event.owner_id, event.seq) == (B.owner_id, 1)

    async def test_seq_contiguous_after_rollback(self) -> None:
        """提交、回滚、提交：seq 是 [1, 2]，回滚不占号。"""
        storage = await self.new_storage()
        await commit_one_event(storage, A)
        with pytest.raises(_Boom):
            async with storage.unit_of_work(A) as uow:
                uow.events.append("test.Happened", {}, label=OWNER_LABEL)
                raise _Boom
        await commit_one_event(storage, A)
        assert [e.seq for e in await self.read_events(storage, A)] == [1, 2]

    async def test_seq_is_per_owner(self) -> None:
        """每位主人的 seq 各自从 1 起。"""
        storage = await self.new_storage()
        await commit_one_event(storage, A)
        await commit_one_event(storage, A)
        await commit_one_event(storage, B)
        assert [e.seq for e in await self.read_events(storage, B)] == [1]
        assert [e.seq for e in await self.read_events(storage, A, after_seq=1)] == [2]

    async def test_concurrent_commits_get_unique_contiguous_seq(self) -> None:
        """100 个并发事务各提交一条：seq 恰好 1..100。"""
        storage = await self.new_storage()
        await asyncio.gather(*(commit_one_event(storage, A) for _ in range(100)))
        events = await self.read_events(storage, A, limit=1000)
        assert [e.seq for e in events] == list(range(1, 101))

    # ---- 查询 ----

    async def _seed_todos(self, storage: Storage) -> None:
        """写五条待办，due 1..5。"""
        statuses = ["open", "done", "open", "snoozed", "open"]
        async with storage.unit_of_work(A) as uow:
            for n, status in enumerate(statuses, start=1):
                await uow.documents.put(A, "agenda.todo", f"t{n}", {"due": n, "status": status},
                                        label=OWNER_LABEL, expected_version=None)

    async def test_query_where_ops_and_desc_order(self) -> None:
        """相等、$in、$lt、$gte、区间组合；order_by 前加 "-" 倒序。"""
        storage = await self.new_storage()
        await self._seed_todos(storage)
        col = "agenda.todo"
        assert await ids_of(storage, A, col, where={"status": {"$in": ["open", "snoozed"]}},
                            order_by="due") == ["t1", "t3", "t4", "t5"]
        assert await ids_of(storage, A, col, where={"due": {"$lt": 3}}) == ["t1", "t2"]
        assert await ids_of(storage, A, col, where={"due": {"$gte": 4}}) == ["t4", "t5"]
        assert await ids_of(storage, A, col, where={"due": {"$gt": 1, "$lte": 3}}) == ["t2", "t3"]
        assert await ids_of(storage, A, col, where={"status": "open"},
                            order_by="-due") == ["t5", "t3", "t1"]
        assert await ids_of(storage, A, col, where={"id": "t4"}) == ["t4"]

    @pytest.mark.parametrize("where", [{"due": {"$ne": 1}}, {"a.b": 1}, {"due": {"$in": 3}}])
    async def test_query_rejects_unsupported_where(self, where: dict[str, Any]) -> None:
        """规范以外的操作符、嵌套字段、形状不对的值：抛 ValueError。"""
        storage = await self.new_storage()
        with pytest.raises(ValueError):
            await storage.documents.query(A, "agenda.todo", where=where)

    async def test_where_compares_by_json_type(self) -> None:
        """按 JSON 值比较：true 不等于 1，"2" 不大于 1，$in 也一样；null 等同缺失。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "bool", {"v": True})
        await put(storage, A, "c", "num", {"v": 1})
        await put(storage, A, "c", "two", {"v": 2})
        await put(storage, A, "c", "str", {"v": "2"})
        await put(storage, A, "c", "null", {"v": None})
        await put(storage, A, "c", "missing", {})
        assert await ids_of(storage, A, "c", where={"v": True}) == ["bool"]
        assert await ids_of(storage, A, "c", where={"v": 1}) == ["num"]
        assert await ids_of(storage, A, "c", where={"v": {"$in": [1]}}) == ["num"]
        assert await ids_of(storage, A, "c", where={"v": {"$gt": 1}}) == ["two"]
        assert await ids_of(storage, A, "c", where={"v": {"$gt": "1"}}) == ["str"]
        assert await ids_of(storage, A, "c", where={"v": "2"}) == ["str"]
        assert await ids_of(storage, A, "c", where={"v": None}) == ["missing", "null"]

    @pytest.mark.parametrize("values", [[1, "a"], [True, 2], [1, [1]]])
    async def test_order_by_mixed_types_is_rejected(self, values: list[Any]) -> None:
        """排序字段的值（不算缺失与 null）不是同一种 JSON 标量：抛 ValueError。"""
        storage = await self.new_storage()
        for n, value in enumerate(values):
            await put(storage, A, "c", f"d{n}", {"v": value})
        await put(storage, A, "c", "none", {"v": None})
        with pytest.raises(ValueError):
            await storage.documents.query(A, "c", order_by="v")

    async def test_order_by_mixed_int_and_float_is_fine(self) -> None:
        """整数与小数同属 JSON 数字，可以一起排序。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "a", {"v": 2})
        await put(storage, A, "c", "b", {"v": 1.5})
        assert await ids_of(storage, A, "c", order_by="v") == ["b", "a"]

    async def test_query_pages_with_after(self) -> None:
        """limit=2 翻三页拿全 5 条，不重不漏；同值按 id 定序；最后一页 next_after 为 None。"""
        storage = await self.new_storage()
        async with storage.unit_of_work(A) as uow:
            for n, due in enumerate([2, 1, 2, 1, 3], start=1):
                await uow.documents.put(A, "c", f"d{n}", {"due": due}, label=OWNER_LABEL,
                                        expected_version=None)
        for order_by, expected in [("due", ["d2", "d4", "d1", "d3", "d5"]),
                                   ("-due", ["d5", "d1", "d3", "d2", "d4"]),
                                   (None, ["d1", "d2", "d3", "d4", "d5"])]:
            seen: list[str] = []
            after: str | None = None
            pages = 0
            while True:
                page = await storage.documents.query(A, "c", order_by=order_by, limit=2,
                                                     after=after)
                pages += 1
                seen += [d.id for d in page.items]
                if page.next_after is None:
                    break
                after = page.next_after
            assert (pages, seen) == (3, expected), order_by

    async def test_query_last_full_page_has_no_cursor(self) -> None:
        """恰好翻完时 next_after 为 None，不多给一页空的。"""
        storage = await self.new_storage()
        for n in range(4):
            await put(storage, A, "c", f"d{n}", {})
        first = await storage.documents.query(A, "c", limit=2)
        assert first.next_after is not None
        second = await storage.documents.query(A, "c", limit=2, after=first.next_after)
        assert [d.id for d in second.items] == ["d2", "d3"]
        assert second.next_after is None

    async def test_query_rejects_bad_or_mismatched_cursor(self) -> None:
        """游标坏了，或拿正序的游标去翻倒序：抛 ValueError。"""
        storage = await self.new_storage()
        for n in range(3):
            await put(storage, A, "c", f"d{n}", {"due": n})
        page = await storage.documents.query(A, "c", order_by="due", limit=1)
        assert page.next_after is not None
        with pytest.raises(ValueError):
            await storage.documents.query(A, "c", order_by="-due", after=page.next_after)
        with pytest.raises(ValueError):
            await storage.documents.query(A, "c", order_by="due", after="不是游标")

    async def test_query_missing_field_sorts_as_largest(self) -> None:
        """排序字段缺失或为 null 的文档当作最大：正序在最后，倒序在最前。"""
        storage = await self.new_storage()
        await put(storage, A, "c", "a", {"due": 2})
        await put(storage, A, "c", "b", {})
        await put(storage, A, "c", "c", {"due": None})
        await put(storage, A, "c", "d", {"due": 1})
        assert await ids_of(storage, A, "c", order_by="due") == ["d", "a", "b", "c"]
        assert await ids_of(storage, A, "c", order_by="-due") == ["b", "c", "a", "d"]

    # ---- 全文检索 ----

    async def test_text_index_is_owner_scoped(self) -> None:
        """A 建的索引 B 搜不到；B 删不着；删掉后 A 也搜不到；删不存在的是空操作。"""
        storage = await self.new_storage()
        await storage.index.upsert(A, "memory", "m1", "季度预算复盘", fields={"kind": "note"})
        assert await storage.index.search(B, "memory", "预算") == []
        [hit] = await storage.index.search(A, "memory", "预算")
        assert (hit.id, hit.fields) == ("m1", {"kind": "note"})
        await storage.index.remove(B, "memory", "m1")  # B 名下没有：空操作，不碰 A 的
        assert [h.id for h in await storage.index.search(A, "memory", "预算")] == ["m1"]
        await storage.index.remove(A, "memory", "m1")
        assert await storage.index.search(A, "memory", "预算") == []
        await storage.index.remove(A, "memory", "m1")  # 再删一次：空操作（索引是派生数据）

    async def test_text_index_upsert_replaces(self) -> None:
        """同 id 再 upsert 就替换旧文本。"""
        storage = await self.new_storage()
        await storage.index.upsert(A, "memory", "m1", "旧的说法", fields={})
        await storage.index.upsert(A, "memory", "m1", "新的说法", fields={})
        assert await storage.index.search(A, "memory", "旧的") == []
        assert [h.id for h in await storage.index.search(A, "memory", "新的")] == ["m1"]

    @pytest.mark.parametrize("text,query", [("老张说预算口径要改", "老张"),
                                            ("和 Acme 的王总吃饭", "王总"),
                                            ("和 Acme 的王总吃饭", "acme")])
    async def test_text_index_finds_chinese_and_mixed(self, text: str, query: str) -> None:
        """两个字的中文名字、中英混排、大小写不敏感都要搜得到。"""
        storage = await self.new_storage()
        await storage.index.upsert(A, "conv", "d1", text, fields={})
        await storage.index.upsert(A, "conv", "d2", "完全无关的一句话", fields={})
        assert [h.id for h in await storage.index.search(A, "conv", query)] == ["d1"]

    # ---- 二进制对象 ----

    async def test_blob_roundtrip_and_isolation(self) -> None:
        """存取一致；B 拿着 A 的引用读不到；同名各存各的；删后读不到。"""
        storage = await self.new_storage()
        ref = await storage.blobs.put(A, "files/a.txt", b"hello", content_type="text/plain",
                                      label=OWNER_LABEL)
        assert (ref.key, ref.size, ref.content_type) == ("files/a.txt", 5, "text/plain")
        assert await storage.blobs.get(A, ref) == b"hello"
        with pytest.raises(NotFound):
            await storage.blobs.get(B, ref)
        await storage.blobs.put(B, "files/a.txt", b"other", content_type="text/plain",
                                label=OWNER_LABEL)
        assert await storage.blobs.get(A, ref) == b"hello"
        await storage.blobs.delete(A, ref)
        with pytest.raises(NotFound):
            await storage.blobs.get(A, ref)
        with pytest.raises(NotFound):
            await storage.blobs.delete(A, ref)

    async def test_index_and_blob_writes_inside_unit_of_work(self) -> None:
        """同一任务在事务里写索引与对象不挂起；提交后都在。"""

        async def scenario() -> None:
            """事务里存文档、建索引、存对象。"""
            storage = await self.new_storage()
            async with storage.unit_of_work(A) as uow:
                await uow.documents.put(A, "c", "x", {}, label=OWNER_LABEL, expected_version=None)
                await storage.index.upsert(A, "memory", "m1", "季度预算复盘", fields={})
                await storage.blobs.put(A, "f/a.txt", b"hi", content_type="text/plain",
                                        label=OWNER_LABEL)
            assert [h.id for h in await storage.index.search(A, "memory", "预算")] == ["m1"]
            ref = BlobRef("f/a.txt", 2, "text/plain")
            assert await storage.blobs.get(A, ref) == b"hi"
            async with storage.unit_of_work(A):
                await storage.index.remove(A, "memory", "m1")
                await storage.blobs.delete(A, ref)
            assert await storage.index.search(A, "memory", "预算") == []
            with pytest.raises(NotFound):
                await storage.blobs.get(A, ref)

        await asyncio.wait_for(scenario(), 5)

    async def test_nested_unit_of_work_in_same_task_raises(self) -> None:
        """同一任务在事务开着时再开事务：立刻抛 RuntimeError，不挂起；外层事务不受影响。"""

        async def scenario() -> None:
            """嵌套开事务。"""
            storage = await self.new_storage()
            async with storage.unit_of_work(A) as outer:
                await outer.documents.put(A, "c", "x", {}, label=OWNER_LABEL,
                                          expected_version=None)
                with pytest.raises(RuntimeError, match="嵌套"):
                    async with storage.unit_of_work(A):
                        pass
            assert await storage.documents.get(A, "c", "x") is not None
            await put(storage, A, "c", "y", {})  # 事务结束后又能正常开

        await asyncio.wait_for(scenario(), 5)

    async def test_index_write_in_failed_unit_of_work_is_discarded(self) -> None:
        """事务里建的索引，事务抛异常回滚后搜不到。"""

        async def scenario() -> None:
            """回滚的事务里 upsert。"""
            storage = await self.new_storage()
            with pytest.raises(_Boom):
                async with storage.unit_of_work(A):
                    await storage.index.upsert(A, "memory", "m1", "季度预算复盘", fields={})
                    raise _Boom
            assert await storage.index.search(A, "memory", "预算") == []

        await asyncio.wait_for(scenario(), 5)

    async def test_blob_writes_in_rolled_back_unit_of_work_are_discarded(self) -> None:
        """回滚的事务里：新存的对象读不到；删的对象仍在；覆盖的对象仍是原内容。"""

        async def scenario() -> None:
            """三种回滚。"""
            storage = await self.new_storage()
            ref = await storage.blobs.put(A, "keep", b"orig", content_type="text/plain",
                                          label=OWNER_LABEL)
            await storage.blobs.put(A, "over", b"orig", content_type="text/plain",
                                    label=OWNER_LABEL)
            over = BlobRef("over", 4, "text/plain")
            new = BlobRef("new", 3, "text/plain")
            with pytest.raises(_Boom):
                async with storage.unit_of_work(A):
                    await storage.blobs.put(A, "new", b"new", content_type="text/plain",
                                            label=OWNER_LABEL)
                    await storage.blobs.delete(A, ref)
                    await storage.blobs.put(A, "over", b"changed", content_type="text/plain",
                                            label=OWNER_LABEL)
                    assert await storage.blobs.get(A, over) == b"changed"  # 事务里看得到自己的
                    raise _Boom
            with pytest.raises(NotFound):
                await storage.blobs.get(A, new)
            assert await storage.blobs.get(A, ref) == b"orig"
            assert await storage.blobs.get(A, over) == b"orig"

        await asyncio.wait_for(scenario(), 5)

    async def test_child_tasks_inside_unit_of_work_join_it(self) -> None:
        """事务里 gather 出的子任务写索引与对象：不挂起，提交后可见；子任务里再开事务抛错。"""

        async def scenario() -> None:
            """子任务写索引与对象。"""
            storage = await self.new_storage()

            async def child() -> None:
                """子任务里写索引与对象。"""
                await storage.index.upsert(A, "memory", "m1", "季度预算复盘", fields={})
                await storage.blobs.put(A, "k", b"v", content_type="text/plain",
                                        label=OWNER_LABEL)

            async def nested() -> None:
                """子任务里嵌套开事务。"""
                async with storage.unit_of_work(A):
                    pass

            async with storage.unit_of_work(A):
                await asyncio.gather(child())
                with pytest.raises(RuntimeError, match="嵌套"):
                    await asyncio.gather(nested())
            assert [h.id for h in await storage.index.search(A, "memory", "预算")] == ["m1"]
            assert await storage.blobs.get(A, BlobRef("k", 1, "text/plain")) == b"v"

        await asyncio.wait_for(scenario(), 5)

    async def test_index_and_blob_writes_for_other_owner_in_unit_of_work_raise(self) -> None:
        """事务开给 A，事务里用 B 的作用域写索引或对象：抛 ValueError，什么都没写进去。"""

        async def scenario() -> None:
            """B 的作用域写进 A 的事务。"""
            storage = await self.new_storage()
            ref = await storage.blobs.put(B, "k", b"b", content_type="text/plain",
                                          label=OWNER_LABEL)
            async with storage.unit_of_work(A):
                with pytest.raises(ValueError):
                    await storage.index.upsert(B, "memory", "m1", "预算", fields={})
                with pytest.raises(ValueError):
                    await storage.index.remove(B, "memory", "m1")
                with pytest.raises(ValueError):
                    await storage.blobs.put(B, "k2", b"x", content_type="text/plain",
                                            label=OWNER_LABEL)
                with pytest.raises(ValueError):
                    await storage.blobs.delete(B, ref)
            assert await storage.index.search(B, "memory", "预算") == []
            assert await storage.blobs.get(B, ref) == b"b"

        await asyncio.wait_for(scenario(), 5)

    async def test_blob_keys_differing_in_case_or_prefix_are_distinct(self) -> None:
        """``Report`` 与 ``report``、``a`` 与 ``a/b`` 是不同的 key，各存各的。"""
        storage = await self.new_storage()
        for key in ["Report", "report", "a", "a/b"]:
            await storage.blobs.put(A, key, key.encode(), content_type="text/plain",
                                    label=OWNER_LABEL)
        for key in ["Report", "report", "a", "a/b"]:
            ref = BlobRef(key, len(key), "text/plain")
            assert await storage.blobs.get(A, ref) == key.encode()
        await storage.blobs.delete(A, BlobRef("a", 1, "text/plain"))
        assert await storage.blobs.get(A, BlobRef("a/b", 3, "text/plain")) == b"a/b"

    # ---- 内核用的入口 ----

    async def test_owners_lists_only_owners_with_data(self) -> None:
        """只写过 A：owners() 只有 A。"""
        storage = await self.new_storage()
        assert [o async for o in storage.owners()] == []
        await put(storage, A, "c", "x", {})
        assert [o async for o in storage.owners()] == [OwnerId("own_a")]

    async def test_on_commit_called_with_max_seq(self) -> None:
        """一次提交三条事件：回调 (A, 3)；回滚与没有事件的提交不回调。"""
        storage = await self.new_storage()
        calls: list[tuple[OwnerId, int]] = []
        storage.on_commit(lambda owner, seq: calls.append((owner, seq)))
        async with storage.unit_of_work(A) as uow:
            for _ in range(3):
                uow.events.append("test.Happened", {}, label=OWNER_LABEL)
        assert calls == [(A.owner_id, 3)]
        with pytest.raises(_Boom):
            async with storage.unit_of_work(A) as uow:
                uow.events.append("test.Happened", {}, label=OWNER_LABEL)
                raise _Boom
        await put(storage, A, "c", "x", {})
        assert calls == [(A.owner_id, 3)]
