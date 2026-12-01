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

    kind: Literal["self", "person", "organization", "matter"]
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
    """记忆里的一个实体（人、组织、事项……）。"""

    id: str
    kind: str
    name: str
    aliases: tuple[str, ...]
    label: Label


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
                       limit: int = 20) -> list[Entity]:
        """按种类与名字找实体。"""
        ...

    async def entity(self, scope: Scope, entity_id: str) -> Entity | None:
        """按 id 取实体。"""
        ...
