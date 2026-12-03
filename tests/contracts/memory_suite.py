"""``MemoryApi`` 的契约（规范第 7.7 节）：假实现与 L7 的真实现都过同一套。

用法：继承 ``MemoryContract``，实现 ``make_memory(clock)`` 与 ``seed_entity(memory, scope, entity)``
（放进一个实体；真实现里实体由记忆自己抽取，协议里没有写入口）。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.contexts.memory.api import AssertionDraft, Entity, SubjectRef
from server.kernel.errors import NotFoundError
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.memory.api import MemoryApi
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)


def draft(value: str = "喜欢茶", **kw: object) -> AssertionDraft:
    """造一份主人亲口说的偏好草稿。"""
    args: dict[str, object] = {"subject": SubjectRef("self", "我"), "predicate": "prefers",
                               "value": value, "provenance": "owner_said",
                               "source_kind": "conversation", "source_ref": None,
                               "label": OWNER_LABEL}
    args.update(kw)
    return AssertionDraft(**args)  # type: ignore[arg-type]


class MemoryContract:
    """``MemoryApi`` 的契约用例。"""

    def make_memory(self, clock: Callable[[], datetime]) -> MemoryApi:
        """造一个空的记忆实现。"""
        raise NotImplementedError

    async def seed_entity(self, memory: MemoryApi, scope: Scope, entity: Entity) -> None:
        """放进一个实体。"""
        raise NotImplementedError

    @pytest.fixture(autouse=True)
    def _env(self) -> None:
        """每条用例一个新实现，时钟停在 ``T0``。"""
        self.mem = self.make_memory(lambda: T0)

    async def test_record_find_forget(self) -> None:
        """记下的能按文字找到、状态 active；忘掉之后找不到，再忘抛 NotFoundError。"""
        item = await self.mem.record(A, draft())
        assert item.state == "active" and item.value == "喜欢茶"
        assert [a.id for a in await self.mem.find(A, text="茶")] == [item.id]
        await self.mem.forget(A, item.id)
        assert await self.mem.find(A, text="茶") == []
        with pytest.raises(NotFoundError):
            await self.mem.forget(A, item.id)

    async def test_correct_and_preferences(self) -> None:
        """改正后换修订号、只剩新值；偏好是主人自己的 prefers 断言。"""
        item = await self.mem.record(A, draft())
        new = await self.mem.correct(A, item.id, "喜欢咖啡")
        assert new.revision_id != item.revision_id and new.value == "喜欢咖啡"
        assert [a.value for a in await self.mem.preferences(A)] == ["喜欢咖啡"]
        assert [a.value for a in await self.mem.find(A, text="喜欢")] == ["喜欢咖啡"]

    async def test_string_subject_is_an_entity_id(self) -> None:
        """字符串主语只认实体 id（``self`` 是主人自己）：「主人」这类字面不是 id，拒（I1）。"""
        assert (await self.mem.record(A, draft(subject="self"))).value == "喜欢茶"
        with pytest.raises(NotFoundError):
            await self.mem.record(A, draft("喜欢咖啡", subject="主人"))

    async def test_free_predicate_is_normalized(self) -> None:
        """谓词按冻结契约是任意字串：随手写的归到谓词表，归不上的落成 ``note.<原文>``，不拒（I1）。"""
        phone = await self.mem.record(A, draft("138", predicate="电话", subject="self"))
        pending = await self.mem.record(A, draft("查一下这家公司", predicate="待核实",
                                                 subject="self"))
        assert (phone.predicate, pending.predicate) == ("contact.phone", "note.待核实")

    async def test_entities_by_alias(self) -> None:
        """实体按名字或别名找得到，按 id 取得到。"""
        await self.seed_entity(self.mem, A, Entity("ent_1", "person", "张三", ("老张",),
                                                   OWNER_LABEL))
        assert [e.id for e in await self.mem.entities(A, q="老张")] == ["ent_1"]
        assert [e.id for e in await self.mem.entities(A, kind="person")] == ["ent_1"]
        found = await self.mem.entity(A, "ent_1")
        assert found is not None and found.name == "张三"

    async def test_isolates_owners(self) -> None:
        """主人 B 看不到也改不了主人 A 的记忆与实体。"""
        item = await self.mem.record(A, draft())
        await self.seed_entity(self.mem, A, Entity("ent_1", "person", "张三", ("老张",),
                                                   OWNER_LABEL))
        assert await self.mem.find(B) == [] and await self.mem.preferences(B) == []
        assert await self.mem.entity(B, "ent_1") is None
        assert await self.mem.entities(B, q="老张") == []
        with pytest.raises(NotFoundError):
            await self.mem.forget(B, item.id)
        with pytest.raises(NotFoundError):
            await self.mem.correct(B, item.id, "越权")
