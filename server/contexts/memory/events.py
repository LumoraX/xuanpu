"""记忆的事件类型：导入本模块即登记。

载荷只放 id 与出处，不放值、名字、谓词原文：事件日志比记忆活得久，忘掉一条之后日志里也不能
留下它说过什么。治理线订阅 ``memory.AssertionForgotten`` 并只读其中的 ``kind``。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.contexts.memory.api import Provenance  # noqa: TC001 —— pydantic 运行时要解析注解
from server.contexts.memory.domain.model import EntityKind  # noqa: TC001 —— 同上
from server.kernel.events.registry import event_type

__all__ = [
    "AssertionCorrected",
    "AssertionForgotten",
    "AssertionRecorded",
    "AssertionRestored",
    "AssertionRetracted",
    "AssertionVerified",
    "ContradictionFound",
    "ContradictionResolved",
    "EntityCreated",
    "EntityForgotten",
    "EntityMerged",
    "EntityUnmerged",
    "ImportCompleted",
    "RelationLinked",
    "RelationUnlinked",
]


@event_type("memory.EntityCreated")
class EntityCreated(BaseModel):
    """建了一个实体（人、组织、事项或主人自己）。"""

    model_config = ConfigDict(extra="forbid")

    entity_id: str
    kind: EntityKind


@event_type("memory.EntityMerged")
class EntityMerged(BaseModel):
    """把 ``merged_id`` 并进了 ``entity_id``（保留的那个）。"""

    model_config = ConfigDict(extra="forbid")

    entity_id: str
    merged_id: str


@event_type("memory.EntityUnmerged")
class EntityUnmerged(BaseModel):
    """把 ``merged_id`` 从 ``entity_id`` 里拆了出来。"""

    model_config = ConfigDict(extra="forbid")

    entity_id: str
    merged_id: str


@event_type("memory.EntityForgotten")
class EntityForgotten(BaseModel):
    """一个实体连同它的断言被忘掉了（真删）。"""

    model_config = ConfigDict(extra="forbid")

    entity_id: str


@event_type("memory.AssertionRecorded")
class AssertionRecorded(BaseModel):
    """记下了一条新断言。"""

    model_config = ConfigDict(extra="forbid")

    assertion_id: str
    subject_id: str
    provenance: Provenance
    is_preference: bool


class _RevisionChange(BaseModel):
    """断言换了当前修订的几种事件共用的载荷：断言 id 与新的当前修订 id。"""

    model_config = ConfigDict(extra="forbid")

    assertion_id: str
    revision_id: str


@event_type("memory.AssertionCorrected")
class AssertionCorrected(_RevisionChange):
    """主人改正了一条断言（新修订，断言 id 不变）。"""


@event_type("memory.AssertionVerified")
class AssertionVerified(_RevisionChange):
    """一条待核实或推演的断言证实了。"""


@event_type("memory.AssertionRetracted")
class AssertionRetracted(_RevisionChange):
    """一条断言被撤回（不再在用，修订历史还在）。"""


@event_type("memory.AssertionRestored")
class AssertionRestored(_RevisionChange):
    """撤回操作把断言恢复到了某次修订。"""


@event_type("memory.AssertionForgotten")
class AssertionForgotten(BaseModel):
    """忘掉了一条断言或一个实体（真删）。

    ``undo_ids`` 是还留着旧值快照的撤回句柄，提交后由本线的处理器逐个丢弃；
    治理线只读 ``kind`` 写一行「删过一条」。
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["assertion", "entity"]
    target_id: str
    undo_ids: list[str]


@event_type("memory.ImportCompleted")
class ImportCompleted(BaseModel):
    """一批导入做完了：只记数，不记内容。"""

    model_config = ConfigDict(extra="forbid")

    batch_id: str
    kind: Literal["contacts", "notes"]
    entities: int
    assertions: int
    notes: int


# 第 3 波（契约稿第 10.2 节；发出者 N5）。关系事件只带 id 与谓词，不带值、名字。


@event_type("memory.RelationLinked")
class RelationLinked(BaseModel):
    """两个实体之间连了一条边。"""

    model_config = ConfigDict(extra="forbid")

    relation_id: str
    subject_id: str
    predicate: str
    object_id: str
    assertion_id: str
    by: Literal["owner", "butler", "derived"]


@event_type("memory.RelationUnlinked")
class RelationUnlinked(BaseModel):
    """拆掉了一条边。"""

    model_config = ConfigDict(extra="forbid")

    relation_id: str


@event_type("memory.ContradictionFound")
class ContradictionFound(BaseModel):
    """发现说法对不上：同主语、同单值谓词、都生效、值不同。"""

    model_config = ConfigDict(extra="forbid")

    contradiction_id: str
    subject_id: str
    predicate: str
    assertion_ids: list[str]


@event_type("memory.ContradictionResolved")
class ContradictionResolved(BaseModel):
    """对不上的说法解决了；``kept_assertion_id`` 是留下的那条，都不留为 ``None``。"""

    model_config = ConfigDict(extra="forbid")

    contradiction_id: str
    kept_assertion_id: str | None
