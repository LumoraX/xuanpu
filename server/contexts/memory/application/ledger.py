"""断言账本：记、找、改、证实、撤回、恢复修订、忘、偏好与修订历史（设计稿 5.3–5.5）。

每次写开一个事务：断言文档、修订、检索、配额与事件同提交；``*_in`` 版本收调用方的事务，
给导入、合并等在自己的事务里用，里面不再开事务。撤回句柄（``undo_id``）追加进被改断言的
``undo_ids``，忘掉时随 ``AssertionForgotten`` 交给处理器丢弃。事件载荷只放 id 与出处。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.memory.adapters.index import NS_ASSERTION, MemoryIndex
from server.contexts.memory.api import AssertionDraft, PreferenceIsGrant
from server.contexts.memory.application._assertions import (
    RecordPlan,
    change_payload,
    new_revision_id,
    payload,
    plan_from,
    reconcile,
    revision_from_draft,
    with_undo,
)
from server.contexts.memory.application._finder import Finder
from server.contexts.memory.domain.model import SELF_ID, AssertionRecord, to_api
from server.contexts.memory.domain.predicates import is_preference
from server.contexts.memory.domain.provenance import check_draft, effective_label, sort_key
from server.contexts.memory.events import AssertionForgotten, AssertionRecorded
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import Label

if TYPE_CHECKING:
    from server.contexts.memory.api import Assertion, SubjectRef
    from server.contexts.memory.application import Clock, Limits, Provider
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.application.projection import MapProjection
    from server.contexts.memory.domain.model import DocState, EntityKind, EntityRecord, Revision
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore, Storage, UnitOfWork

OWNER_STATED = frozenset({"owner_said", "verified"})
"""主人说过或证实过的出处：改、撤、忘它们要主人亲口。"""

__all__ = ["OWNER_STATED", "Ledger", "RecordPlan"]


class Ledger(Finder):
    """断言账本；读的部分（``find``、``preferences``、``get``、``history``）在 ``Finder``。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock, limits: Limits,
                 entities: Entities) -> None:
        """注入存储（延迟取）、时钟、上限与实体服务。"""
        super().__init__(storage=storage, entities=entities)
        self._clock = clock
        self._limits = limits
        self.projection: MapProjection | None = None
        """关系版图的投影钩子（N5）；段关着时为 None，事务与第一版逐字相同。"""

    def _index(self) -> MemoryIndex:
        """当前存储的检索（事务开着时写索引属于这个事务）。"""
        return MemoryIndex(self._storage().index)

    # ---- 记 ----

    async def plan_record(self, scope: Scope, draft: AssertionDraft) -> RecordPlan:
        """只读地算出 ``record`` 会怎么做（命令层据此先登记撤回）。

        Raises:
            NotFoundError: 主语是本主人名下不存在的实体 id。
        """
        store = self._storage().documents
        await self._subject_kind(store, scope, draft.subject)
        subject = await self._entities.lookup_subject(store, scope, draft.subject)
        return await self._plan(store, scope, subject, draft)

    async def _plan(self, store: DocumentStore, scope: Scope, subject: EntityRecord | None,
                    draft: AssertionDraft) -> RecordPlan:
        """读同主语、同谓词的在用断言算计划；主语还不存在就是新断言。"""
        if subject is None:
            return plan_from((), draft)
        rows = await self._docs.all_assertions(store, scope, where={
            "subject_id": subject.id, "predicate": draft.predicate, "state": "active"})
        return plan_from((a for a, _ in rows), draft)

    async def _subject_kind(self, store: DocumentStore, scope: Scope,
                            subject: str | SubjectRef) -> EntityKind:
        """主语的种类（校验草稿要用，先于建主语）；实体 id 不存在抛 ``NotFoundError``。"""
        if not isinstance(subject, str):
            return subject.kind
        if subject in ("self", SELF_ID):
            return "self"
        found = await self._entities.lookup(store, scope, subject)
        if found is None:
            raise NotFoundError("主语实体不存在")
        return found.kind

    async def record(self, scope: Scope, draft: AssertionDraft, *, plan: RecordPlan | None = None,
                     undo_id: str | None = None, batch_id: str | None = None) -> Assertion:
        """在自己的事务里记下一条断言；见 ``record_in``。"""
        async with self._storage().unit_of_work(scope) as uow:
            rec = await self.record_in(uow, scope, draft, plan=plan, undo_id=undo_id,
                                       batch_id=batch_id)
        return to_api(rec)

    async def record_in(self, uow: UnitOfWork, scope: Scope, draft: AssertionDraft, *,
                        plan: RecordPlan | None = None, undo_id: str | None = None,
                        batch_id: str | None = None) -> AssertionRecord:
        """在调用方的事务里记下一条断言：校验出处 → 定标签 → 解析（必要时建）主语 → 按计划写。

        Raises:
            ProvenanceViolation / PreferenceIsGrant / UnknownPredicate / InvalidRequestError:
                草稿不合规则（见 ``check_draft``）。
            NotFoundError: 主语是不存在的实体 id。
            ConflictError: 给的计划与事务里重算的对不上。
            MemoryLimitReached: 实体数或断言数到了上限（整个事务回滚）。
        """
        kind = await self._subject_kind(uow.documents, scope, draft.subject)
        check_draft(draft, subject_kind=kind)
        label = effective_label(draft.label, draft.predicate, kind)
        subject = await self._entities.resolve_in(uow, scope, draft.subject, create=True,
                                                  label=draft.label)
        if subject is None:  # create=True 时只有 bug 才会走到这里
            raise RuntimeError("建主语失败")
        chosen = reconcile(plan, await self._plan(uow.documents, scope, subject, draft))
        if chosen.kind == "existing":
            return await self._attach_in(uow, scope, chosen.assertion_id, undo_id)
        rev = revision_from_draft(draft, assertion_id=chosen.assertion_id,
                                  subject_id=subject.id, label=label, now=self._clock())
        if chosen.kind == "supersede":
            old, version = await self._load(uow.documents, scope, chosen.assertion_id)
            return await self._change_in(uow, scope, old, version, current=rev, state="active",
                                         undo_id=undo_id, event="memory.AssertionCorrected")
        return await self._insert_in(uow, scope, rev, subject, undo_id=undo_id,
                                     batch_id=batch_id)

    async def _insert_in(self, uow: UnitOfWork, scope: Scope, rev: Revision,
                         subject: EntityRecord, *, undo_id: str | None,
                         batch_id: str | None) -> AssertionRecord:
        """新断言落库：先查配额，再写修订、断言、检索与 ``AssertionRecorded``。"""
        await self._docs.bump_quota(uow, scope, assertions=1, limits=self._limits)
        rec = AssertionRecord(
            id=rev.assertion_id, state="active", current=rev,
            is_preference=is_preference(rev.predicate), undo_ids=with_undo((), undo_id),
            batch_id=batch_id, created_at=rev.recorded_at)
        await self._docs.put_revision(uow, scope, rev)
        await self._docs.put_assertion(uow, scope, rec, expected_version=None)
        await self._index().put_assertion(scope, rec, subject.name)
        if self.projection is not None:
            await self.projection.assertion_changed(uow, scope, None, rec)
        uow.events.append("memory.AssertionRecorded", payload(AssertionRecorded(
            assertion_id=rec.id, subject_id=subject.id, provenance=rev.provenance,
            is_preference=rec.is_preference)), label=rev.label)
        return rec

    async def _attach_in(self, uow: UnitOfWork, scope: Scope, assertion_id: str,
                         undo_id: str | None) -> AssertionRecord:
        """交回已有的断言；给了撤回句柄就挂上去（不发事件、不加配额）。"""
        rec, version = await self._load(uow.documents, scope, assertion_id)
        undo_ids = with_undo(rec.undo_ids, undo_id)
        if undo_ids == rec.undo_ids:
            return rec
        rec = replace(rec, undo_ids=undo_ids)
        await self._docs.put_assertion(uow, scope, rec, expected_version=version)
        return rec

    async def attach_undo(self, scope: Scope, assertion_id: str, undo_id: str) -> None:
        """只给命令层补挂撤回句柄；断言不存在抛 ``NotFoundError``。"""
        async with self._storage().unit_of_work(scope) as uow:
            await self._attach_in(uow, scope, assertion_id, undo_id)

    # ---- 换当前修订或状态 ----

    async def _change_in(self, uow: UnitOfWork, scope: Scope, old: AssertionRecord,
                         version: int, *, current: Revision, state: DocState,
                         undo_id: str | None, event: str,
                         new_revision: bool = True) -> AssertionRecord:
        """换当前修订或状态：写新修订（如有）、按版本改断言、重建索引、发事件。"""
        new = replace(old, current=current, state=state,
                      is_preference=is_preference(current.predicate),
                      undo_ids=with_undo(old.undo_ids, undo_id))
        if new_revision:
            await self._docs.put_revision(uow, scope, current)
        await self._docs.put_assertion(uow, scope, new, expected_version=version)
        await self._reindex_in(uow, scope, new)
        if self.projection is not None:
            await self.projection.assertion_changed(uow, scope, old, new)
        uow.events.append(event, change_payload(event, new), label=current.label)
        return new

    async def _reindex_in(self, uow: UnitOfWork, scope: Scope, a: AssertionRecord) -> None:
        """在用的放进检索（正文带主语名），撤回的从检索移除。"""
        if a.state != "active":
            await self._index().remove(scope, NS_ASSERTION, a.id)
            return
        subject = await self._entities.lookup(uow.documents, scope, a.current.subject_id)
        if subject is None:
            raise RuntimeError("断言的主语实体不见了：记账坏了")
        await self._index().put_assertion(scope, a, subject.name)

    async def _active(self, uow: UnitOfWork, scope: Scope,
                      assertion_id: str) -> tuple[AssertionRecord, int]:
        """读一条在用的断言；不存在抛 ``NotFoundError``，已撤回抛 ``ConflictError``。"""
        rec, version = await self._load(uow.documents, scope, assertion_id)
        if rec.state != "active":
            raise ConflictError("断言已撤回，先恢复再改")
        return rec, version

    async def correct(self, scope: Scope, assertion_id: str, new_value: str, *,
                      source_kind: str = "owner_message", source_ref: str | None = None,
                      undo_id: str | None = None) -> Assertion:
        """主人改正一条在用断言：新修订、出处主人说的、主人可信度（敏感度沿用），id 不变。

        Raises:
            NotFoundError: 本主人名下没有这条断言。
            ConflictError: 断言已撤回。
            InvalidRequestError: 新值为空或超长、来源种类不认识。
        """
        async with self._storage().unit_of_work(scope) as uow:
            rec = await self._correct_in(uow, scope, assertion_id, new_value,
                                         source_kind=source_kind, source_ref=source_ref,
                                         undo_id=undo_id)
        return to_api(rec)

    async def _correct_in(self, uow: UnitOfWork, scope: Scope, assertion_id: str,
                          new_value: str, *, source_kind: str, source_ref: str | None,
                          undo_id: str | None) -> AssertionRecord:
        """在调用方的事务里改正；新修订照草稿规则校验一遍。"""
        old, version = await self._active(uow, scope, assertion_id)
        cur = old.current
        kind = await self._subject_kind(uow.documents, scope, cur.subject_id)
        label = effective_label(Label(scope.compartment, "owner", cur.label.sensitivity),
                                cur.predicate, kind)
        draft = AssertionDraft(
            subject=cur.subject_id, predicate=cur.predicate, value=new_value,
            provenance="owner_said", source_kind=source_kind, source_ref=source_ref,
            label=label, valid_from=cur.valid_from, valid_to=cur.valid_to,
            applies_to=cur.applies_to)
        check_draft(draft, subject_kind=kind)
        rev = revision_from_draft(draft, assertion_id=old.id, subject_id=cur.subject_id,
                                  label=label, now=self._clock())
        return await self._change_in(uow, scope, old, version, current=rev, state="active",
                                     undo_id=undo_id, event="memory.AssertionCorrected")

    async def confirm(self, scope: Scope, assertion_id: str, *, evidence_ref: str,
                      undo_id: str | None = None) -> Assertion:
        """证实一条待核实或推演的断言：出处已证实、可信度 verified、来源引用是证据。

        Raises:
            InvalidRequestError: 没给证据。
            NotFoundError: 没有这条断言。
            ConflictError: 已撤回，或出处不是待核实 / 推演。
        """
        if not evidence_ref.strip():
            raise InvalidRequestError("证实要给证据引用")
        async with self._storage().unit_of_work(scope) as uow:
            old, version = await self._active(uow, scope, assertion_id)
            cur = old.current
            if cur.provenance not in ("pending", "inferred"):
                raise ConflictError("只有待核实或推演的断言需要证实")
            rev = replace(cur, id=new_revision_id(), provenance="verified",
                          source_ref=evidence_ref, recorded_at=self._clock(),
                          label=Label(cur.label.compartment, "verified", cur.label.sensitivity))
            new = await self._change_in(uow, scope, old, version, current=rev, state="active",
                                        undo_id=undo_id, event="memory.AssertionVerified")
        return to_api(new)

    async def retract(self, scope: Scope, assertion_id: str, *,
                      undo_id: str | None = None) -> Assertion:
        """撤回一条在用断言：状态改为 retracted，修订历史留着，从检索移除。"""
        async with self._storage().unit_of_work(scope) as uow:
            new = await self.retract_in(uow, scope, assertion_id, undo_id=undo_id)
        return to_api(new)

    async def retract_in(self, uow: UnitOfWork, scope: Scope, assertion_id: str, *,
                         undo_id: str | None = None) -> AssertionRecord:
        """在调用方的事务里撤回一条在用断言（几条要一起撤时用）。"""
        old, version = await self._active(uow, scope, assertion_id)
        return await self._change_in(uow, scope, old, version, current=old.current,
                                     state="retracted", undo_id=undo_id,
                                     event="memory.AssertionRetracted", new_revision=False)

    async def restore(self, scope: Scope, assertion_id: str, *, revision_id: str,
                      state: DocState) -> Assertion:
        """撤回用：把当前修订指回这条断言自己的某次修订，并设状态。

        Raises:
            NotFoundError: 没有这条断言，或修订不是它的。
            InvalidRequestError: 状态不是 active / retracted。
        """
        if state not in ("active", "retracted"):
            raise InvalidRequestError("只能恢复成在用或已撤回")
        async with self._storage().unit_of_work(scope) as uow:
            new = await self.restore_in(uow, scope, assertion_id, revision_id=revision_id,
                                        state=state)
        return to_api(new)

    async def restore_in(self, uow: UnitOfWork, scope: Scope, assertion_id: str, *,
                         revision_id: str, state: DocState) -> AssertionRecord:
        """在调用方的事务里恢复修订（几条要一起恢复时用）；规则同 ``restore``。"""
        old, version = await self._load(uow.documents, scope, assertion_id)
        rev = await self._docs.revision(uow.documents, scope, revision_id)
        if rev is None or rev.assertion_id != old.id:
            raise NotFoundError("这条断言没有这次修订")
        return await self._change_in(uow, scope, old, version, current=rev, state=state,
                                     undo_id=None, event="memory.AssertionRestored",
                                     new_revision=False)

    # ---- 忘 ----

    async def owner_stated_about(self, scope: Scope, entity_id: str) -> bool:
        """以 ``entity_id`` 为主语的断言里（任何状态）有没有主人说的或已证实的。"""
        rows = await self._docs.all_assertions(self._storage().documents, scope,
                                               where={"subject_id": entity_id})
        return any(a.current.provenance in OWNER_STATED for a, _ in rows)

    async def forget(self, scope: Scope, assertion_id: str) -> None:
        """真删一条断言：修订、文档、检索一个事务删光，配额减一，发 ``AssertionForgotten``。

        Raises:
            NotFoundError: 本主人名下没有这条断言（含已经忘掉的）。
        """
        async with self._storage().unit_of_work(scope) as uow:
            rec, _ = await self._load(uow.documents, scope, assertion_id)
            undo_ids = await self.forget_in(uow, scope, rec)
            uow.events.append("memory.AssertionForgotten", payload(AssertionForgotten(
                kind="assertion", target_id=rec.id, undo_ids=list(undo_ids))),
                label=Label(scope.compartment, "owner"))

    async def forget_in(self, uow: UnitOfWork, scope: Scope,
                        record: AssertionRecord) -> tuple[str, ...]:
        """在调用方的事务里删一条断言的全部修订、文档、检索，配额减一；交回撤回句柄，不发事件。"""
        rec, version = await self._load(uow.documents, scope, record.id)
        await self._docs.delete_revisions_of(uow, scope, rec.id)
        await self._docs.delete_assertion(uow, scope, rec.id, version=version)
        await self._index().remove(scope, NS_ASSERTION, rec.id)
        await self._docs.bump_quota(uow, scope, assertions=-1, limits=self._limits)
        if self.projection is not None:
            await self.projection.assertion_changed(uow, scope, rec, None)
        return rec.undo_ids

    # ---- 偏好 ----

    async def plan_preference(self, scope: Scope, predicate: str) -> AssertionRecord | None:
        """同谓词在用的偏好（最新那条）；没有返回 None。"""
        return await self._preference(self._storage().documents, scope, predicate)

    async def _preference(self, store: DocumentStore, scope: Scope,
                          predicate: str) -> AssertionRecord | None:
        """从给定的文档存储读同谓词在用的偏好。"""
        rows = await self._docs.all_assertions(store, scope, where={
            "subject_id": SELF_ID, "predicate": predicate, "is_preference": True,
            "state": "active"})
        return min((a for a, _ in rows), key=sort_key, default=None)

    async def set_preference(self, scope: Scope, predicate: str, value: str, *,
                             applies_to: EffectClass = EffectClass.OWNER_DOMAIN,
                             source_kind: str = "owner_message", source_ref: str | None = None,
                             undo_id: str | None = None) -> Assertion:
        """设一条偏好：同谓词已有就改正它（同值且主人说的就原样交回），没有就记一条主人说的。

        Raises:
            InvalidRequestError: 谓词不是偏好。
            PreferenceIsGrant: 想管主人地盘以外的动作（等于长期授权）。
        """
        if not is_preference(predicate):
            raise InvalidRequestError("偏好的谓词是 prefers 或 pref. 开头")
        if applies_to != EffectClass.OWNER_DOMAIN:
            raise PreferenceIsGrant("这等于长期授权，偏好只管主人自己地盘里的事")
        async with self._storage().unit_of_work(scope) as uow:
            existing = await self._preference(uow.documents, scope, predicate)
            if existing is None:
                rec = await self.record_in(uow, scope, AssertionDraft(
                    subject=SELF_ID, predicate=predicate, value=value, provenance="owner_said",
                    source_kind=source_kind, source_ref=source_ref,
                    label=Label(scope.compartment, "owner"), applies_to=applies_to),
                    undo_id=undo_id)
            elif existing.current.value == value and existing.current.provenance == "owner_said":
                rec = await self._attach_in(uow, scope, existing.id, undo_id)
            else:
                rec = await self._correct_in(uow, scope, existing.id, value,
                                             source_kind=source_kind, source_ref=source_ref,
                                             undo_id=undo_id)
        return to_api(rec)
