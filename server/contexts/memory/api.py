"""记忆上下文的公开协议与值类型（规范第 7.7 节）。

别的上下文只经这里读写管家的记忆。含外部内容的断言只能以 ``pending`` 进来。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.gate.ports import EffectClass
    from server.kernel.scope import Label, Scope

Provenance = Literal["owner_said", "verified", "pending", "inferred"]
"""来源：主人说的、已证实、待核实、推演的。"""

AssertionState = Literal["active", "corrected", "retracted"]


@dataclass(frozen=True)
class SubjectRef:
    """断言说的是谁或什么。"""

    kind: Literal["self", "person", "organization", "matter", "document"]
    name: str


class ProvenanceViolation(InvalidRequestError, ValueError):  # noqa: N818 —— 名字由计划定
    """出处与标签不合：外部内容不是 pending、主人说的不是主人可信度等。

    同时是 ``ValueError``，冻结契约里「构造时抛 ValueError」的约定不变；HTTP 400。
    """

    code = "provenance_violation"


class PreferenceIsGrant(InvalidRequestError, ValueError):  # noqa: N818 —— 名字由计划定
    """偏好想管主人地盘以外的动作：那等于长期授权，偏好不收。HTTP 400。"""

    code = "preference_is_grant"


def _check_provenance(label: Label, provenance: Provenance) -> None:
    """外部内容（标签 trust 为 external）只能以 pending 进来，否则抛 ``ProvenanceViolation``。"""
    if label.trust == "external" and provenance != "pending":
        raise ProvenanceViolation("含外部内容的断言只能以 pending 进来")


@dataclass(frozen=True)
class AssertionDraft:
    """待记下的一条断言。"""

    subject: str | SubjectRef
    predicate: str
    value: str
    provenance: Provenance
    source_kind: str
    source_ref: str | None
    label: Label
    confidence: float = 1.0
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    applies_to: EffectClass | None = None

    def __post_init__(self) -> None:
        """校验外部内容只能待核实。"""
        _check_provenance(self.label, self.provenance)


@dataclass(frozen=True)
class Assertion:
    """已记下的断言：草稿字段加 id、记录时间、状态、修订号。"""

    subject: str | SubjectRef
    predicate: str
    value: str
    provenance: Provenance
    source_kind: str
    source_ref: str | None
    label: Label
    id: str
    recorded_at: datetime
    state: AssertionState
    revision_id: str
    confidence: float = 1.0
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    applies_to: EffectClass | None = None


@dataclass(frozen=True)
class Entity:
    """记忆里的一个实体（人、组织、事项、文档……）。"""

    id: str
    kind: str
    name: str
    aliases: tuple[str, ...]
    label: Label
    state: str = "active"
    matter_ref: str | None = None
    file_ref: str | None = None


@dataclass(frozen=True)
class Relation:
    """两个实体之间经一条或几条边相连（契约稿第 9.1 节）。

    边是生效的 ``rel.*`` 断言（值是实体 id）与值是实体 id 的 ``works_at`` 断言，两个方向都可走。

    Attributes:
        subject_id: 一头的实体 id。
        subject_name: 一头的实体名（给人看）。
        predicate: 关系的谓词（``works_at``、``rel.*``……）。
        object_id: 另一头的实体 id。
        object_name: 另一头的实体名。
        assertion_ids: 这条关系出自哪些断言。
        provenance: 路径上最弱的出处。
        hops: 几跳；1 = 直接相连。
        label: 路径上最严的标签。
        relation_id: 一跳且是 ``memory.relation`` 里的边时给（``memory.unlink`` 用），多跳为 ``None``。
    """

    subject_id: str
    subject_name: str
    predicate: str
    object_id: str
    object_name: str
    assertion_ids: tuple[str, ...]
    provenance: Provenance
    hops: int
    label: Label
    relation_id: str | None = None


@dataclass(frozen=True)
class Contradiction:
    """说法对不上：同主语、同单值谓词、都生效、值不同（契约稿第 9.1 节）。

    Attributes:
        id: ``"ctr_"`` 加 ULID。
        subject_id: 主语实体 id。
        predicate: 单值谓词。
        assertion_ids: 对不上的断言，至少 2 条。
        values: 各自的值。
        found_at: 发现的时间。
        state: 还开着，或已解决。
        kept_assertion_id: 解决时留下的那条。
        label: 涉及断言里最严的标签。
        subject_name: 给人看的主语名（与 ``Relation.subject_name`` 同一来源）。
    """

    id: str
    subject_id: str
    predicate: str
    assertion_ids: tuple[str, ...]
    values: tuple[str, ...]
    found_at: datetime
    state: Literal["open", "resolved"]
    kept_assertion_id: str | None
    label: Label
    subject_name: str = ""


class MemoryApi(Protocol):
    """记忆的公开入口。"""

    async def record(self, scope: Scope, draft: AssertionDraft) -> Assertion:
        """记下一条断言。"""
        ...

    async def find(self, scope: Scope, *, subject: str | SubjectRef | None = None,
                   text: str | None = None, limit: int = 20,
                   include_inactive: bool = False) -> list[Assertion]:
        """按主体与文字找有效的断言。

        ``include_inactive`` 为真时连同已撤回的（``retracted``）与被改掉的旧修订
        （``corrected``，每个旧修订一条）一起返回。
        """
        ...

    async def correct(self, scope: Scope, assertion_id: str, new_value: str) -> Assertion:
        """改正一条断言，返回新的那条。"""
        ...

    async def forget(self, scope: Scope, assertion_id: str) -> None:
        """忘掉一条断言（真删）。"""
        ...

    async def preferences(self, scope: Scope) -> list[Assertion]:
        """主人的偏好。"""
        ...

    async def entities(self, scope: Scope, *, kind: str | None = None, q: str | None = None,
                       limit: int = 20, include_inactive: bool = False) -> list[Entity]:
        """按种类与名字找实体。"""
        ...

    async def entity(self, scope: Scope, entity_id: str) -> Entity | None:
        """按 id 取实体。"""
        ...

    async def related(self, scope: Scope, *, entity_id: str | None = None, text: str | None = None,
                      hops: int = 2, limit: int = 20) -> list[Relation]:
        """与一个实体相连的实体（第 3 波，契约稿第 9.1 节）。

        ``entity_id`` 与 ``text`` 必须给且只给一个，``hops`` 在 1..3，否则 ``ValueError``；结果按
        ``hops`` 升序、再按断言数降序；已删、已撤回的断言与别的隔间的断言不算边。
        """
        ...

    async def semantic(self, scope: Scope, text: str, *, limit: int = 20) -> list[Assertion]:
        """按意思找断言；向量不可用或索引超额时退回 ``find(text=…)``。"""
        ...

    async def semantic_mode(self, scope: Scope) -> Literal["vector", "text"]:
        """语义检索现在用的是向量还是退回了文字。"""
        ...

    async def contradictions(self, scope: Scope, *, subject: str | None = None,
                             state: Literal["open", "resolved", "all"] = "open"
                             ) -> list[Contradiction]:
        """说法对不上的地方：只看单值谓词。"""
        ...
