"""记忆的领域模型：实体、断言的修订与当前状态，以及它们与文档 body、对外值类型的互转。

文档存储里的 body 不带 id 与标签（两者是文档自己的属性），时间一律存 UTC 微秒串。
读 body 时字段缺了就抛 ``KeyError``、取值不认识就抛 ``ValueError``，不悄悄补默认值。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

from server.contexts.memory.api import Assertion, Entity, Provenance
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from server.kernel.scope import Label

EntityKind = Literal["self", "person", "organization", "matter", "document"]
EntityState = Literal["active", "inactive"]
"""实体的生命周期状态：有效或已停用。"""
SourceKind = Literal["owner_message", "conversation", "form", "observation", "inference", "import"]
"""来源种类；``conversation`` 与 ``owner_message`` 同义，原样存下（冻结契约用前者）。"""
DocState = Literal["active", "retracted"]
"""断言文档的状态；``corrected`` 只出现在对外的旧修订上，不是文档状态。"""

SELF_ID = "ent_self"
"""主人自己那个实体的固定 id。"""
MAX_VALUE = 2000
"""断言值最长字数。"""
MAX_PENDING_VALUE = 500
"""外部内容（只能 pending）的值最长字数：只收摘要，原文不进记忆。"""

PROVENANCE_RANK: dict[str, int] = {"owner_said": 0, "verified": 1, "pending": 2, "inferred": 3}
"""出处的排序号：主人说的、已证实、待核实、推演。"""

ENTITY_KINDS: tuple[str, ...] = get_args(EntityKind)
ENTITY_STATES: tuple[str, ...] = get_args(EntityState)
SOURCE_KINDS: tuple[str, ...] = get_args(SourceKind)
DOC_STATES: tuple[str, ...] = get_args(DocState)


@dataclass(frozen=True)
class EntityRecord:
    """记忆里的一个实体（文档 ``memory.entity``）。

    ``undo_ids`` 是还指着它的撤回句柄；``merge_moves`` 是被合并进来时搬过来的断言 id，
    ``merged_aliases`` 是合并时并进来的别名，撤回（拆开）时据此逐条搬回。
    """

    id: str
    kind: EntityKind
    name: str
    aliases: tuple[str, ...]
    external_refs: tuple[str, ...]
    matter_ref: str | None
    merged_into: str | None
    label: Label
    created_at: datetime
    undo_ids: tuple[str, ...] = ()
    merge_moves: tuple[str, ...] = ()
    merged_aliases: tuple[str, ...] = ()
    state: EntityState = "active"
    file_ref: str | None = None


@dataclass(frozen=True)
class Revision:
    """断言的一次修订（文档 ``memory.assertion_revision``，只新建）。

    同一断言的各次修订共用 ``assertion_id``。
    """

    id: str
    assertion_id: str
    subject_id: str
    predicate: str
    value: str
    provenance: Provenance
    source_kind: SourceKind
    source_ref: str | None
    confidence: float
    valid_from: datetime | None
    valid_to: datetime | None
    recorded_at: datetime
    applies_to: EffectClass | None
    label: Label


@dataclass(frozen=True)
class AssertionRecord:
    """一条断言的当前状态（文档 ``memory.assertion``）：当前修订、状态、撤回句柄、所属导入批。"""

    id: str
    state: DocState
    current: Revision
    is_preference: bool
    undo_ids: tuple[str, ...]
    batch_id: str | None
    created_at: datetime


def stamp(dt: datetime) -> str:
    """带时区的时间转成 UTC 微秒串；不带时区抛 ``ValueError``。"""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def unstamp(text: str) -> datetime:
    """读回 ``stamp`` 写下的时间串；不带时区抛 ``ValueError``。"""
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError("存着的时间不带时区")
    return dt


def _stamp_opt(dt: datetime | None) -> str | None:
    """可空时间转串。"""
    return None if dt is None else stamp(dt)


def _unstamp_opt(text: str | None) -> datetime | None:
    """可空时间串读回。"""
    return None if text is None else unstamp(text)


def _pick(value: Any, allowed: tuple[str, ...], what: str) -> Any:
    """取值必须在 ``allowed`` 里，否则抛 ``ValueError``（存着的数据坏了，不悄悄改写）。"""
    if value not in allowed:
        raise ValueError(f"存着的{what}不认识")
    return value


def entity_body(e: EntityRecord) -> dict[str, Any]:
    """实体转文档 body（不含 id 与标签）。"""
    return {
        "kind": e.kind, "name": e.name, "aliases": list(e.aliases),
        "external_refs": list(e.external_refs), "matter_ref": e.matter_ref,
        "file_ref": e.file_ref, "state": e.state,
        "merged_into": e.merged_into, "created_at": stamp(e.created_at),
        "undo_ids": list(e.undo_ids), "merge_moves": list(e.merge_moves),
        "merged_aliases": list(e.merged_aliases),
    }


def entity_from(id: str, body: dict[str, Any], label: Label) -> EntityRecord:  # noqa: A002
    """从文档读回实体；旧数据缺 ``state`` / ``file_ref`` 时按有效、无文件引用读回。"""
    raw_state = body.get("state", "active")
    return EntityRecord(
        id=id, kind=cast("EntityKind", _pick(body["kind"], ENTITY_KINDS, "实体种类")),
        name=body["name"], aliases=tuple(body["aliases"]),
        external_refs=tuple(body["external_refs"]), matter_ref=body["matter_ref"],
        merged_into=body["merged_into"], label=label, created_at=unstamp(body["created_at"]),
        undo_ids=tuple(body["undo_ids"]), merge_moves=tuple(body["merge_moves"]),
        merged_aliases=tuple(body["merged_aliases"]),
        state=cast("EntityState", _pick(raw_state, ENTITY_STATES, "实体状态")),
        file_ref=body.get("file_ref"),
    )


def revision_body(r: Revision) -> dict[str, Any]:
    """修订转文档 body（不含 id 与标签）。"""
    return {
        "assertion_id": r.assertion_id, "subject_id": r.subject_id, "predicate": r.predicate,
        "value": r.value, "provenance": r.provenance, "source_kind": r.source_kind,
        "source_ref": r.source_ref, "confidence": r.confidence,
        "valid_from": _stamp_opt(r.valid_from), "valid_to": _stamp_opt(r.valid_to),
        "recorded_at": stamp(r.recorded_at),
        "applies_to": None if r.applies_to is None else r.applies_to.value,
    }


def revision_from(id: str, body: dict[str, Any], label: Label) -> Revision:  # noqa: A002
    """从文档读回修订；body 里多出的键（如断言里内嵌的 ``id``）不读。"""
    applies_to = body["applies_to"]
    return Revision(
        id=id, assertion_id=body["assertion_id"], subject_id=body["subject_id"],
        predicate=body["predicate"], value=body["value"],
        provenance=cast("Provenance", _pick(body["provenance"], tuple(PROVENANCE_RANK), "出处")),
        source_kind=cast("SourceKind", _pick(body["source_kind"], SOURCE_KINDS, "来源种类")),
        source_ref=body["source_ref"], confidence=float(body["confidence"]),
        valid_from=_unstamp_opt(body["valid_from"]), valid_to=_unstamp_opt(body["valid_to"]),
        recorded_at=unstamp(body["recorded_at"]),
        applies_to=None if applies_to is None else EffectClass(applies_to), label=label,
    )


def assertion_body(a: AssertionRecord) -> dict[str, Any]:
    """断言转文档 body：顶层放查询要用的字段，``current`` 是带 id 的完整当前修订。"""
    cur = a.current
    return {
        "state": a.state, "subject_id": cur.subject_id, "predicate": cur.predicate,
        "provenance": cur.provenance, "rank": PROVENANCE_RANK[cur.provenance],
        "is_preference": a.is_preference, "batch_id": a.batch_id, "undo_ids": list(a.undo_ids),
        "created_at": stamp(a.created_at), "current": {"id": cur.id, **revision_body(cur)},
    }


def assertion_from(id: str, body: dict[str, Any], label: Label) -> AssertionRecord:  # noqa: A002
    """从文档读回断言；当前修订的标签就是断言文档的标签。"""
    cur = body["current"]
    return AssertionRecord(
        id=id, state=cast("DocState", _pick(body["state"], DOC_STATES, "断言状态")),
        current=revision_from(cur["id"], cur, label), is_preference=bool(body["is_preference"]),
        undo_ids=tuple(body["undo_ids"]), batch_id=body["batch_id"],
        created_at=unstamp(body["created_at"]),
    )


def history_to_api(a: AssertionRecord, r: Revision) -> Assertion:
    """断言的某次旧修订转成对外值：id 是断言 id、修订号是那次修订、状态 ``corrected``。"""
    return Assertion(
        subject=r.subject_id, predicate=r.predicate, value=r.value, provenance=r.provenance,
        source_kind=r.source_kind, source_ref=r.source_ref, label=r.label, id=a.id,
        recorded_at=r.recorded_at, state="corrected", revision_id=r.id,
        confidence=r.confidence, valid_from=r.valid_from, valid_to=r.valid_to,
        applies_to=r.applies_to,
    )


def to_api(a: AssertionRecord) -> Assertion:
    """断言的当前状态转成对外值：主语是实体 id，状态照文档，修订号是当前修订。"""
    cur = a.current
    return Assertion(
        subject=cur.subject_id, predicate=cur.predicate, value=cur.value,
        provenance=cur.provenance, source_kind=cur.source_kind, source_ref=cur.source_ref,
        label=cur.label, id=a.id, recorded_at=cur.recorded_at, state=a.state,
        revision_id=cur.id, confidence=cur.confidence, valid_from=cur.valid_from,
        valid_to=cur.valid_to, applies_to=cur.applies_to,
    )


def to_api_entity(e: EntityRecord) -> Entity:
    """实体转成对外值。"""
    return Entity(
        id=e.id, kind=e.kind, name=e.name, aliases=e.aliases, label=e.label,
        state=e.state, matter_ref=e.matter_ref, file_ref=e.file_ref,
    )
