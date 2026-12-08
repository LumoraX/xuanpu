"""归位事实时的主语：领会里的称呼换成记忆认的主语（I1 端到端暴露的 L8 ↔ L7 缺口）。

记忆的字符串主语只认实体 id（``self`` 是主人自己）。管家曾把「主人」、事项目标这类字面原样交过去，
记忆抛「主语实体不存在」，回复里接上「归位出错」或「没能记成待核实」。假记忆曾收下任意字符串，
盖住了这个缺口；现在它与真记忆一样拒（契约 ``memory_suite.test_string_subject_is_an_entity_id``）。
"""

from __future__ import annotations

from server.contexts.memory.api import Entity, SubjectRef
from server.contexts.steward.application.filing import subject_of
from server.contexts.steward.application.progress import TurnProgress
from server.contexts.steward.domain.intent import FactDraft
from server.kernel.scope import OWNER_LABEL
from tests.fakes.memory import FakeMemory
from tests.fakes.scope import scope_for
from tests.server.steward.test_turn_filing import matters, rig, say

A = scope_for("own_a")


async def test_self_words_become_self() -> None:
    """「主人」「我」「owner」都是主人自己。"""
    memory = FakeMemory()
    assert [
        await subject_of(memory, A, w, "self") for w in ("主人", "我", "Owner")
    ] == ["self"] * 3


async def test_known_name_or_alias_becomes_entity_id() -> None:
    """同种类下名字或别名恰好对上一个已有实体：交它的 id；跨种类不误挂。"""
    memory = FakeMemory()
    await memory.add_entity(A, Entity("ent_9", "organization", "云帆科技", ("云帆",), OWNER_LABEL))
    assert await subject_of(memory, A, "云帆科技", "organization") == "ent_9"
    assert await subject_of(memory, A, "云帆", "organization") == "ent_9"
    assert await subject_of(memory, A, "云帆科技", "document") == SubjectRef("document", "云帆科技")


async def test_unknown_name_uses_explicit_kind_without_person_fallback() -> None:
    """没见过的名字严格按给定种类建引用，绝不以 person 兜底。"""
    memory = FakeMemory()
    assert await subject_of(memory, A, "老张", "person") == SubjectRef("person", "老张")
    assert await subject_of(memory, A, "壁仞科技", "organization") == SubjectRef(
        "organization", "壁仞科技"
    )
    assert await subject_of(memory, A, "03-需求规格", "document") == SubjectRef(
        "document", "03-需求规格"
    )


async def test_document_fact_creates_matter_vault_file_and_attributes() -> None:
    """文档类事实会自动定位/新建项目、在资料库动态创建 Markdown 文档并记录文档属性。"""
    r = rig()
    msg = await say(r, "壁仞项目第一阶段的《03-需求规格说明书》已经评审通过了")
    filing = r.runner._tools._filing
    progress = TurnProgress(r.docs, A, msg.id)
    fact = FactDraft(
        subject="03-需求规格说明书",
        subject_kind="document",
        predicate="状态",
        value="已经评审通过",
        matter_name="壁仞项目",
        folder="第一阶段",
        attributes={"阶段": "第一阶段"},
    )
    owner_ids = await filing.file_facts(A, msg, [fact], tainted=False, progress=progress)
    assert len(owner_ids) == 1

    # 自动建立了「壁仞项目」并在资料库下生成了对应 Markdown 文档
    by_id = await matters(r.w)
    assert "壁仞项目" in by_id.values()
    mid = next(k for k, v in by_id.items() if v == "壁仞项目")
    files = await r.w.vault.list(A, matter_id=mid)
    assert [(f.folder, f.name) for f in files] == [("第一阶段", "03-需求规格说明书.md")]
    content = (await r.w.vault.get(A, files[0].id)).data.decode("utf-8")
    assert "壁仞项目" in content and "第一阶段" in content and "已经评审通过" in content

    # 记忆里记录在 document 主语上，包含状态和阶段属性，而非 person
    assertions = await r.w.memory.find(A, subject=SubjectRef("document", "03-需求规格说明书"))
    vals = {a.predicate: a.value for a in assertions}
    assert vals["note.状态"] == "已经评审通过"
    assert vals["note.阶段"] == "第一阶段"

