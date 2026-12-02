"""归位事实时的主语：领会里的称呼换成记忆认的主语（I1 端到端暴露的 L8 ↔ L7 缺口）。

记忆的字符串主语只认实体 id（``self`` 是主人自己）。管家曾把「主人」、事项目标这类字面原样交过去，
记忆抛「主语实体不存在」，回复里接上「归位出错」或「没能记成待核实」。假记忆曾收下任意字符串，
盖住了这个缺口；现在它与真记忆一样拒（契约 ``memory_suite.test_string_subject_is_an_entity_id``）。
"""

from __future__ import annotations

from server.contexts.memory.api import Entity, SubjectRef
from server.contexts.steward.application.filing import subject_of
from server.kernel.scope import OWNER_LABEL
from tests.fakes.memory import FakeMemory
from tests.fakes.scope import scope_for

A = scope_for("own_a")


async def test_self_words_become_self() -> None:
    """「主人」「我」「owner」都是主人自己。"""
    memory = FakeMemory()
    assert [await subject_of(memory, A, w) for w in ("主人", "我", "Owner")] == ["self"] * 3


async def test_known_name_or_alias_becomes_entity_id() -> None:
    """名字或别名恰好对上一个已有实体：交它的 id。"""
    memory = FakeMemory()
    await memory.add_entity(A, Entity("ent_9", "organization", "云帆科技", ("云帆",), OWNER_LABEL))
    assert await subject_of(memory, A, "云帆科技") == "ent_9"
    assert await subject_of(memory, A, "云帆") == "ent_9"


async def test_unknown_name_is_a_person_reference() -> None:
    """没见过的名字：按名字引用一个人（记忆没有就新建）。"""
    memory = FakeMemory()
    assert await subject_of(memory, A, "老张") == SubjectRef("person", "老张")

