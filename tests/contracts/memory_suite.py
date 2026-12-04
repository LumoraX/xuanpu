"""``MemoryApi`` 的契约（规范第 7.7 节）：假实现与 L7 的真实现都过同一套。

用法：继承 ``MemoryContract``，实现 ``make_memory(clock)`` 与 ``seed_entity(memory, scope, entity)``
（放进一个实体；真实现里实体由记忆自己抽取，协议里没有写入口）。

第 3 波的加法（契约稿第 9.1 节）写在混入类 ``MemoryV2Contract`` 里，沿用同两个钩子；``MemoryContract``
本身不加用例（它已被 L7 的真实现继承，开工前收口 C19）。假实现在 W3-0 混入，N5 混进自己的真实现。
本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.contexts.memory.api import AssertionDraft, Entity, SubjectRef
from server.kernel.errors import NotFoundError
from server.kernel.scope import OWNER_LABEL, Compartment, Label, Scope
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.memory.api import Assertion, MemoryApi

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


REALM = Scope(A.owner_id, Compartment("realm", "realm_1"), A.actor)
"""主人 A 在某个组织隔间里的作用域。"""
REALM_LABEL = Label(REALM.compartment, "owner")
ZHOU = Entity("ent_zhou", "person", "老周", (), OWNER_LABEL)
LI = Entity("ent_li", "person", "老李", (), OWNER_LABEL)
WANG = Entity("ent_wang", "person", "老王", (), OWNER_LABEL)
ACME = Entity("ent_acme", "organization", "Acme", (), OWNER_LABEL)
BETA = Entity("ent_beta", "organization", "Beta", (), OWNER_LABEL)


def edge(subject: str, predicate: str, value: str, *, label: Label = OWNER_LABEL) -> AssertionDraft:
    """造一条主人说的、主语是实体 id 的断言（边或单值属性）。"""
    return AssertionDraft(subject=subject, predicate=predicate, value=value,
                          provenance="owner_said", source_kind="conversation", source_ref=None,
                          label=label)


class MemoryV2Contract:
    """``MemoryApi`` 第 3 波加法的契约：关系、语义检索与矛盾（混入类，钩子同 ``MemoryContract``）。"""

    def make_memory(self, clock: Callable[[], datetime]) -> MemoryApi:
        """钩子：造一个空的记忆实现。"""
        raise NotImplementedError

    async def seed_entity(self, memory: MemoryApi, scope: Scope, entity: Entity) -> None:
        """钩子：放进一个实体。"""
        raise NotImplementedError

    async def _people(self, *scopes: Scope) -> MemoryApi:
        """新记忆，在每个作用域放进老周、老李、老王、Acme、Beta。"""
        mem = self.make_memory(lambda: T0)
        for scope in scopes or (A,):
            for entity in (ZHOU, LI, WANG, ACME, BETA):
                await self.seed_entity(mem, scope, entity)
        return mem

    async def _chain(self, mem: MemoryApi) -> list[Assertion]:
        """老周 —同事— 老李 —任职— Acme。"""
        return [await mem.record(A, edge("ent_zhou", "rel.colleague", "ent_li")),
                await mem.record(A, edge("ent_li", "works_at", "ent_acme"))]

    async def test_related_two_hops(self) -> None:
        """两跳：先老李（一跳、同事），再 Acme（两跳、任职）；``hops=1`` 只到老李。"""
        mem = await self._people()
        await self._chain(mem)
        rels = await mem.related(A, entity_id="ent_zhou", hops=2)
        assert [(r.object_id, r.predicate, r.hops) for r in rels] == [
            ("ent_li", "rel.colleague", 1), ("ent_acme", "works_at", 2)]
        assert rels[0].object_name == "老李" and rels[0].provenance == "owner_said"
        assert len(rels[1].assertion_ids) == 2
        assert [r.hops for r in await mem.related(A, entity_id="ent_zhou", hops=1)] == [1]

    async def test_related_requires_one_of(self) -> None:
        """``entity_id`` 与 ``text`` 必须给且只给一个，``hops`` 在 1..3。"""
        mem = await self._people()
        for kwargs in ({"entity_id": "ent_zhou", "text": "老周"}, {},
                       {"entity_id": "ent_zhou", "hops": 0}, {"entity_id": "ent_zhou", "hops": 4}):
            with pytest.raises(ValueError):
                await mem.related(A, **kwargs)  # type: ignore[arg-type]

    async def test_related_by_text(self) -> None:
        """按名字查与按实体 id 查结果相同。"""
        mem = await self._people()
        await self._chain(mem)
        by_id = await mem.related(A, entity_id="ent_zhou")
        assert by_id and await mem.related(A, text="老周") == by_id

    async def test_forgotten_not_in_related_semantic(self) -> None:
        """忘掉的断言不进关系，也不进语义检索。"""
        mem = await self._people()
        colleague, _ = await self._chain(mem)
        await mem.forget(A, colleague.id)
        assert await mem.related(A, entity_id="ent_zhou") == []
        assert colleague.id not in {a.id for a in await mem.semantic(A, "ent_li")}

    async def test_compartments_not_linked(self) -> None:
        """组织隔间里记的边，在私人隔间里不相连。"""
        mem = await self._people(A, REALM)
        await mem.record(REALM, edge("ent_zhou", "rel.colleague", "ent_li", label=REALM_LABEL))
        assert [r.object_id for r in await mem.related(REALM, entity_id="ent_zhou")] == ["ent_li"]
        assert await mem.related(A, entity_id="ent_zhou") == []

    async def test_contradiction_single_valued_only(self) -> None:
        """单值谓词（任职）两个值都生效 → 一条矛盾；多值关系（同事）不算。"""
        mem = await self._people()
        await mem.record(A, edge("ent_li", "works_at", "ent_acme"))
        await mem.record(A, edge("ent_li", "works_at", "ent_beta"))
        await mem.record(A, edge("ent_li", "rel.colleague", "ent_zhou"))
        await mem.record(A, edge("ent_li", "rel.colleague", "ent_wang"))
        found = await mem.contradictions(A)
        assert len(found) == 1
        assert (found[0].subject_id, found[0].predicate, found[0].state) == (
            "ent_li", "works_at", "open")
        assert len(found[0].assertion_ids) == 2 and found[0].id.startswith("ctr_")
        assert await mem.contradictions(A, subject="ent_zhou") == []
        assert await mem.contradictions(B) == []

    async def test_semantic_falls_back_to_text_mode(self) -> None:
        """没有向量时 ``semantic_mode`` 是 ``text``，``semantic`` 与 ``find(text=…)`` 一样。"""
        mem = await self._people()
        await mem.record(A, draft("喜欢茶"))
        await mem.record(A, draft("喜欢咖啡"))
        assert await mem.semantic_mode(A) == "text"
        assert {a.id for a in await mem.semantic(A, "茶")} == \
            {a.id for a in await mem.find(A, text="茶")}
