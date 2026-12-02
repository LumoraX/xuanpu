"""账本的私有辅助：记录计划、由草稿造修订、事件载荷、``find`` 的排序与文字匹配。

都是纯函数，不碰存储；``Ledger`` 编排它们。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from ulid import ULID

from server.contexts.memory.adapters.index import assertion_text
from server.contexts.memory.domain.model import PROVENANCE_RANK, DocState, Revision
from server.contexts.memory.domain.names import bigram_score, normalize
from server.contexts.memory.domain.predicates import is_preference
from server.contexts.memory.events import (
    AssertionCorrected,
    AssertionRestored,
    AssertionRetracted,
    AssertionVerified,
)
from server.kernel.errors import ConflictError
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from pydantic import BaseModel

    from server.contexts.memory.api import AssertionDraft
    from server.contexts.memory.domain.model import AssertionRecord, SourceKind
    from server.kernel.scope import Label

__all__ = [
    "CHANGE_EVENTS", "RecordPlan", "change_payload", "new_assertion_id", "new_revision_id",
    "payload", "plan_from", "rank_key", "reconcile", "revision_from_draft", "text_hits",
    "with_undo",
]

PlanKind = Literal["existing", "supersede", "new"]

CHANGE_EVENTS: dict[str, type[BaseModel]] = {
    "memory.AssertionCorrected": AssertionCorrected,
    "memory.AssertionVerified": AssertionVerified,
    "memory.AssertionRetracted": AssertionRetracted,
    "memory.AssertionRestored": AssertionRestored,
}
"""断言换了当前修订或状态的四种事件；载荷都是断言 id 与当前修订 id。"""


@dataclass(frozen=True)
class RecordPlan:
    """``record`` 要怎么做（只读算出，命令层据此先登记撤回）。

    - ``existing``：同主语、同谓词、同值的一条已在用且出处不低于草稿，交回它；
    - ``supersede``：新的主人说的让同主语同谓词的一条非主人出处的在用断言转入修订历史；
      同值而草稿（主人说的或已证实）出处更高时也是它：加一次带草稿出处与标签的新修订；
    - ``new``：新断言，``assertion_id`` 是预先分好的 id。

    ``prior_revision_id``、``prior_state`` 是被交回或被取代那条在计划时的当前修订与状态。
    """

    kind: PlanKind
    assertion_id: str
    prior_revision_id: str | None
    prior_state: DocState | None


def new_assertion_id() -> str:
    """新断言 id：``asr_`` 加 ULID。"""
    return f"asr_{ULID()}"


def new_revision_id() -> str:
    """新修订 id：``rev_`` 加 ULID。"""
    return f"rev_{ULID()}"


_UPGRADING = frozenset({"owner_said", "verified"})
"""能把同值的旧断言升上来的出处。"""


def _upgrades(new: str, old: str) -> bool:
    """同值时新草稿是否把旧断言的出处升上来：只有主人说的、已证实的能升，且要比旧的高。"""
    return new in _UPGRADING and PROVENANCE_RANK[new] < PROVENANCE_RANK[old]


def plan_from(active: Iterable[AssertionRecord], draft: AssertionDraft) -> RecordPlan:
    """由同主语、同谓词的在用断言算出记录计划（设计稿 5.3 第 4、5 条）。"""
    rows = sorted(active, key=lambda a: (-a.current.recorded_at.timestamp(), a.id))
    for a in rows:
        if a.current.value == draft.value:
            if _upgrades(draft.provenance, a.current.provenance):
                # 主人亲口说（或证实）了一条外面来的线索、推演：新修订带上主人的出处与标签
                return RecordPlan("supersede", a.id, a.current.id, a.state)
            return RecordPlan("existing", a.id, a.current.id, a.state)
    if draft.provenance == "owner_said":
        # 取最新那条非主人出处的；其余出处并存，矛盾留给 N5
        for a in rows:
            if a.current.provenance != "owner_said":
                return RecordPlan("supersede", a.id, a.current.id, a.state)
    return RecordPlan("new", new_assertion_id(), None, None)


def reconcile(given: RecordPlan | None, actual: RecordPlan) -> RecordPlan:
    """事务里重算的计划与调用方先算的对不上就抛 ``ConflictError``（撤回登记会对不上号）。

    ``new`` 用调用方预先分好的 id。
    """
    if given is None:
        return actual
    same = given.kind == actual.kind and (
        given.kind == "new" or (given.assertion_id == actual.assertion_id
                                and given.prior_revision_id == actual.prior_revision_id))
    if not same:
        raise ConflictError("记忆刚有变动，请重试")
    return given


def revision_from_draft(draft: AssertionDraft, *, assertion_id: str, subject_id: str,
                        label: Label, now: datetime) -> Revision:
    """由（已校验的）草稿造一次修订；偏好没给 ``applies_to`` 时就是主人地盘。"""
    applies_to = draft.applies_to
    if applies_to is None and is_preference(draft.predicate):
        applies_to = EffectClass.OWNER_DOMAIN
    source_kind: SourceKind = draft.source_kind  # type: ignore[assignment]  # check_draft 已校验
    return Revision(
        id=new_revision_id(), assertion_id=assertion_id, subject_id=subject_id,
        predicate=draft.predicate, value=draft.value, provenance=draft.provenance,
        source_kind=source_kind, source_ref=draft.source_ref, confidence=draft.confidence,
        valid_from=draft.valid_from, valid_to=draft.valid_to, recorded_at=now,
        applies_to=applies_to, label=label)


def with_undo(undo_ids: tuple[str, ...], undo_id: str | None) -> tuple[str, ...]:
    """把撤回句柄追加进去；没给或已在里面就原样交回。"""
    if undo_id is None or undo_id in undo_ids:
        return undo_ids
    return (*undo_ids, undo_id)


def payload(model: BaseModel) -> dict[str, Any]:
    """事件模型转成落库的载荷。"""
    return model.model_dump(mode="json")


def change_payload(event_type: str, a: AssertionRecord) -> dict[str, Any]:
    """四种「换了当前修订或状态」事件的载荷：只有断言 id 与当前修订 id。"""
    model = CHANGE_EVENTS[event_type]
    return payload(model(assertion_id=a.id, revision_id=a.current.id))


def text_hits(text: str, a: AssertionRecord, subject_name: str) -> bool:
    """断言的检索正文是否命中 ``text``：与存储的检索一样，按空白切词、每个词都要出现。"""
    hay = normalize(assertion_text(a, subject_name))
    return all(term in hay for term in normalize(text).split())


def rank_key(a: AssertionRecord, text: str | None,
             subject_name: str) -> tuple[int, float, float, str]:
    """``find`` 的排序键：出处在前；同出处内按与 ``text`` 的二元组相似度降序，再新的在前。"""
    cur = a.current
    score = 0.0 if text is None else bigram_score(text, f"{subject_name} {cur.value}")
    return (PROVENANCE_RANK[cur.provenance], -score, -cur.recorded_at.timestamp(), a.id)
