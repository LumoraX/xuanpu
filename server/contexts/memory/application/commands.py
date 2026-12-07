"""记忆命令的处理函数：先向撤回登记处登记、再开事务改，失败丢弃句柄（L6 的约定）。

每个处理函数 ``async (scope, payload, ctx) -> CommandResult``。要撤回的命令先只读算好反向命令
（``record`` 用 ``plan_record``，改正、证实、撤回先读当前修订与状态，改实体先读旧名字与别名，
新建先生成 id），再 ``register`` 拿句柄，把句柄号交给服务方法在同一个事务里挂到被改的记录上；
服务方法抛错（含被取消）时屏蔽取消把句柄丢掉，异常原样抛出。撤回摘要只写动作，不含值与名字。

外部内容（``ctx.labels`` 里有 ``trust="external"``）的规矩，闸门 R1 只拦修改与删除，这里补上新建：

- 新建的记录标 ``external``；``memory.record`` 只能 ``pending``（不然 ``AssertionDraft`` 抛
  ``ProvenanceViolation``），计划若要取代已有的断言就拒绝，计划是「已有同值」时原样交回、不改；
- 两种导入一律拒绝：外面来的内容不能导入成主人说的；
- 新记录的 id 一律在这里生成，入参里没有（见 ``forms.py``）。

主人闸（见 ``_owner_gate.py``）：

- 要主人可信度的数据：``memory.correct``、``memory.set_preference``（落成主人说的）；
  ``memory.retract``、``memory.forget`` 的目标是主人说的或已证实的时；``memory.forget_entity``、
  ``memory.merge_entities``、``memory.update_entity`` 动到的实体是主人建的或身上有主人说过、证实过的断言时；
- 要主人定（主人本人或来源「主人自己说的」，且数据都是主人可信度）：``memory.confirm``、以
  ``verified`` 记一条、撤回专用的 ``memory.restore_revision``、``memory.restore_entity``；
- 从资料库的文件导入：主人本人照办；别人（管家）只在资料库交回了文件标签时照办，按文件标签记、
  不抬可信度；没交回标签的拒绝（见 ``imports._file_origin``，读到文件才知道有没有标签）。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import anyio

from server.contexts.memory.api import (
    AssertionDraft,
    PreferenceIsGrant,
    ProvenanceViolation,
    SubjectRef,
)
from server.contexts.memory.application._owner_gate import (
    has_external,
    record_label,
    require_owner,
    require_owner_words,
)
from server.contexts.memory.application.entities import _UNSET, new_entity_id
from server.contexts.memory.application.imports import new_batch_id
from server.contexts.memory.application.ledger import OWNER_STATED
from server.contexts.memory.domain.errors import AmbiguousSubject
from server.contexts.memory.domain.model import SELF_ID, to_api_entity
from server.contexts.memory.domain.predicates import is_preference, normalize_predicate
from server.contexts.memory.forms import (
    AssertionTarget,
    ConfirmInput,
    CorrectInput,
    CreateEntityInput,
    EntityTarget,
    ForgetImportInput,
    ImportContactsInput,
    ImportNotesInput,
    MergeInput,
    ReclassifyEntityInput,
    RecordInput,
    RestoreEntityInput,
    RestoreRevisionInput,
    SetPreferenceInput,
    UpdateEntityInput,
    assertion_json,
    entity_json,
    import_json,
)
from server.kernel.commands import CommandResult
from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from pydantic import BaseModel

    from server.contexts.memory.application import Provider
    from server.contexts.memory.application._assertions import RecordPlan
    from server.contexts.memory.application.service import MemoryService
    from server.contexts.memory.domain.model import (
        AssertionRecord,
        EntityKind,
        EntityRecord,
        EntityState,
    )
    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

__all__ = ["MemoryCommands", "join_aliases", "record_label", "split_aliases"]

type _Apply = Callable[[str], Awaitable[dict[str, Any]]]

_ALIAS_SPLIT = re.compile(r"[,，、\n]")
"""别名文本的分隔符：半角、全角逗号，顿号，换行。"""


def split_aliases(text: str) -> tuple[str, ...]:
    """把逗号分隔的别名文本拆开；各段去首尾空白，只由分隔符留下的空段不算别名。"""
    return tuple(part.strip() for part in _ALIAS_SPLIT.split(text) if part.strip())


def join_aliases(aliases: Sequence[str]) -> str:
    """别名拼回逗号分隔的文本（撤回时还原用）。"""
    return ",".join(aliases)


_SELF_NAMES = frozenset({"self", "我", "主人", "me", "owner"})
"""当作主人自己的主语写法（比较前去空白、转小写）。"""


def _draft_label(scope: Scope, labels: Sequence[Label], provenance: str) -> Label:
    """记一条的标签：同 ``record_label``；声明是推演的，主人或已证实的可信度降成 ``inferred``（只降不升）。"""
    label = record_label(scope, labels)
    if provenance == "inferred" and label.trust in ("owner", "verified"):
        return Label(label.compartment, "inferred", label.sensitivity)
    return label


def _form_ref(ctx: CommandContext) -> str:
    """这次表单提交的引用：闸门判定号。"""
    return f"form:{ctx.decision_id}"


def _restore(rec: AssertionRecord, state: str | None = None) -> dict[str, Any]:
    """恢复到 ``rec`` 当前修订与状态的反向命令入参。"""
    return {"assertion_id": rec.id, "revision_id": rec.current.id,
            "state": state if state is not None else rec.state}


def _entity_data(e: EntityRecord) -> dict[str, Any]:
    """实体结果的字典。"""
    return entity_json(to_api_entity(e))


class MemoryCommands:
    """记忆的全部命令处理函数；服务与撤回登记处延迟取（组合时还没装好）。"""

    def __init__(self, *, service: Provider[MemoryService],
                 undo: Provider[UndoRegistry]) -> None:
        """注入记忆服务与撤回登记处。"""
        self._service = service
        self._undo = undo

    async def _with_undo(self, scope: Scope, *, command: str, inverse: Mapping[str, Any],
                         summary: str, apply: _Apply) -> CommandResult:
        """先登记撤回拿句柄，再改；改的时候抛错（含取消）就屏蔽取消丢弃句柄，原样抛。"""
        undo = self._undo()
        handle = await undo.register(scope, command=command, inverse=inverse, summary=summary)
        try:
            data = await apply(handle.undo_id)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await undo.discard(scope, handle.undo_id)
            raise
        return CommandResult(ok=True, data=data, undo=handle)

    async def _guard_entities(self, scope: Scope, ctx: CommandContext,
                              *entity_ids: str) -> None:
        """动到的实体是主人建的、或身上有主人说过证实过的断言时，要主人可信度的数据。"""
        svc = self._service()
        for entity_id in entity_ids:
            e = await svc.entities_svc.get(scope, entity_id, follow=False)
            if e is None:
                continue  # 不存在的交给服务方法报 NotFoundError
            if e.label.trust in ("owner", "verified") \
                    or await svc.ledger.owner_stated_about(scope, e.id):
                require_owner_words(scope, ctx)
                return

    async def _guard_assertion(self, scope: Scope, ctx: CommandContext,
                               assertion_id: str) -> None:
        """目标断言是主人说的或已证实的，要主人可信度的数据。"""
        rec = await self._service().ledger.get(scope, assertion_id)
        if rec.current.provenance in OWNER_STATED:
            require_owner_words(scope, ctx)

    # ---- 实体 ----

    async def create_entity(self, scope: Scope, payload: BaseModel,
                            ctx: CommandContext) -> CommandResult:
        """建一个实体；id 在这里生成，撤回就是忘掉它。"""
        assert isinstance(payload, CreateEntityInput)
        entity_id = new_entity_id()
        aliases = split_aliases(payload.aliases)
        label = record_label(scope, ctx.labels)

        async def apply(undo_id: str) -> dict[str, Any]:
            """在自己的事务里建实体并挂上句柄。"""
            e = await self._service().entities_svc.create(
                scope, kind=payload.kind, name=payload.name, aliases=aliases,
                matter_ref=payload.matter_ref, file_ref=payload.file_ref, label=label,
                entity_id=entity_id, undo_id=undo_id)
            return _entity_data(e)

        return await self._with_undo(scope, command="memory.forget_entity",
                                     inverse={"entity_id": entity_id},
                                     summary="记下一个人或一件事", apply=apply)

    async def update_entity(self, scope: Scope, payload: BaseModel,
                            ctx: CommandContext) -> CommandResult:
        """改名字或别名；撤回还原旧的。"""
        assert isinstance(payload, UpdateEntityInput)
        if payload.name is None and payload.aliases is None:
            raise InvalidRequestError("名字与别名至少改一样")
        await self._guard_entities(scope, ctx, payload.entity_id)
        svc = self._service()
        old = await svc.entities_svc.get(scope, payload.entity_id, follow=False)
        if old is None:
            raise NotFoundError("实体不存在")
        aliases = None if payload.aliases is None else split_aliases(payload.aliases)

        async def apply(undo_id: str) -> dict[str, Any]:
            """改实体并挂上句柄。"""
            e = await svc.entities_svc.update(scope, payload.entity_id, name=payload.name,
                                              aliases=aliases, undo_id=undo_id)
            return _entity_data(e)

        inverse = {"entity_id": old.id, "name": old.name, "aliases": join_aliases(old.aliases)}
        return await self._with_undo(scope, command="memory.restore_entity", inverse=inverse,
                                     summary="改了一个人或事的名字", apply=apply)

    async def reclassify_entity(self, scope: Scope, payload: BaseModel,
                                ctx: CommandContext) -> CommandResult:
        """调整实体种类及可选名字/引用；撤回还原原状。"""
        assert isinstance(payload, ReclassifyEntityInput)
        await self._guard_entities(scope, ctx, payload.entity_id)
        svc = self._service()
        old = await svc.entities_svc.get(scope, payload.entity_id, follow=False)
        if old is None:
            raise NotFoundError("实体不存在")
        fields = payload.model_fields_set
        matter_ref: str | None | object = (
            payload.matter_ref if "matter_ref" in fields else _UNSET
        )
        file_ref: str | None | object = (
            payload.file_ref if "file_ref" in fields else _UNSET
        )

        async def apply(undo_id: str) -> dict[str, Any]:
            """改类并挂上句柄。"""
            e = await svc.entities_svc.reclassify(
                scope, payload.entity_id, kind=payload.kind, name=payload.name,
                matter_ref=matter_ref, file_ref=file_ref, undo_id=undo_id)
            return _entity_data(e)

        inverse: dict[str, Any] = {
            "entity_id": old.id, "name": old.name, "aliases": join_aliases(old.aliases),
            "kind": None if old.kind == "self" else old.kind,
            "matter_ref": old.matter_ref, "file_ref": old.file_ref,
            "state": old.state, "restore_refs": True,
        }
        return await self._with_undo(scope, command="memory.restore_entity", inverse=inverse,
                                     summary="调整了一个实体的种类", apply=apply)

    async def deactivate_entity(self, scope: Scope, payload: BaseModel,
                                ctx: CommandContext) -> CommandResult:
        """停用实体（软失效，可撤回/恢复）。"""
        assert isinstance(payload, EntityTarget)
        return await self._change_entity_state(scope, payload.entity_id, "inactive",
                                               summary="停用了一个实体", ctx=ctx)

    async def reactivate_entity(self, scope: Scope, payload: BaseModel,
                                ctx: CommandContext) -> CommandResult:
        """恢复已停用的实体。"""
        assert isinstance(payload, EntityTarget)
        return await self._change_entity_state(scope, payload.entity_id, "active",
                                               summary="恢复了一个实体", ctx=ctx)

    async def _change_entity_state(self, scope: Scope, entity_id: str,
                                   state: EntityState, *, summary: str,
                                   ctx: CommandContext) -> CommandResult:
        """切换实体生命周期状态并登记还原撤回。"""
        await self._guard_entities(scope, ctx, entity_id)
        svc = self._service()
        old = await svc.entities_svc.get(scope, entity_id, follow=False)
        if old is None:
            raise NotFoundError("实体不存在")

        async def apply(undo_id: str) -> dict[str, Any]:
            """写回状态并挂上撤回句柄。"""
            e = await svc.entities_svc.set_state(scope, entity_id, state, undo_id=undo_id)
            return _entity_data(e)

        inverse = {
            "entity_id": old.id, "name": old.name, "aliases": join_aliases(old.aliases),
            "state": old.state,
        }
        return await self._with_undo(scope, command="memory.restore_entity", inverse=inverse,
                                     summary=summary, apply=apply)

    async def restore_entity(self, scope: Scope, payload: BaseModel,
                             ctx: CommandContext) -> CommandResult:
        """撤回用：还原名字、别名、种类、引用与状态（不可再撤）。"""
        assert isinstance(payload, RestoreEntityInput)
        require_owner(scope, ctx)
        e = await self._service().entities_svc.restore(
            scope, payload.entity_id, name=payload.name, aliases=split_aliases(payload.aliases),
            kind=payload.kind,
            matter_ref=payload.matter_ref if payload.restore_refs else _UNSET,
            file_ref=payload.file_ref if payload.restore_refs else _UNSET,
            state=payload.state)
        return CommandResult(ok=True, data=_entity_data(e))

    async def merge_entities(self, scope: Scope, payload: BaseModel,
                             ctx: CommandContext) -> CommandResult:
        """合并重复的；撤回就是拆开。"""
        assert isinstance(payload, MergeInput)
        await self._guard_entities(scope, ctx, payload.keep_id, payload.merge_id)

        async def apply(undo_id: str) -> dict[str, Any]:
            """合并并把句柄挂到保留者上。"""
            keep = await self._service().lifecycle.merge(scope, payload.keep_id,
                                                         payload.merge_id, undo_id=undo_id)
            return _entity_data(keep)

        return await self._with_undo(scope, command="memory.unmerge_entities",
                                     inverse={"entity_id": payload.merge_id},
                                     summary="合并了两个重复的", apply=apply)

    async def unmerge_entities(self, scope: Scope, payload: BaseModel,
                               ctx: CommandContext) -> CommandResult:
        """拆开合并（不可再撤）。"""
        assert isinstance(payload, EntityTarget)
        e = await self._service().lifecycle.unmerge(scope, payload.entity_id)
        return CommandResult(ok=True, data=_entity_data(e))

    async def forget_entity(self, scope: Scope, payload: BaseModel,
                            ctx: CommandContext) -> CommandResult:
        """忘掉一个实体连同它的全部断言（真删，不可撤回）。"""
        assert isinstance(payload, EntityTarget)
        await self._guard_entities(scope, ctx, payload.entity_id)
        await self._service().lifecycle.forget_entity(scope, payload.entity_id)
        return CommandResult(ok=True, data={"entity_id": payload.entity_id, "forgotten": True})

    # ---- 断言 ----

    async def record(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """记一条断言；外部内容只能待核实、不能改已有的。"""
        assert isinstance(payload, RecordInput)
        if payload.provenance == "verified":
            require_owner(scope, ctx)
        subject = await self._subject(scope, payload.subject, payload.subject_kind)
        # 外部内容声称主人说的：草稿构造时就抛 ProvenanceViolation，什么都没登记、没写
        draft = AssertionDraft(
            subject=subject, predicate=normalize_predicate(payload.predicate),
            value=payload.value,
            provenance=payload.provenance, source_kind=payload.source_kind or "form",
            source_ref=payload.source_ref or _form_ref(ctx),
            label=_draft_label(scope, ctx.labels, payload.provenance),
            confidence=payload.confidence,
            valid_from=payload.valid_from, valid_to=payload.valid_to)
        return await self._record_planned(scope, draft, external=has_external(ctx.labels),
                                          summary="记下一条关于某人的事")

    async def _subject(self, scope: Scope, subject: str,
                       kind: EntityKind | None) -> str | SubjectRef:
        """入参里的主语：实体 id 原样；给了种类按名字引用；没给种类只认已有唯一实体，禁止按 person 兜底。

        Raises:
            AmbiguousSubject: 同名的不止一个。
            InvalidRequestError: 实体不存在且未指定 ``subject_kind``。
        """
        name = subject.strip()
        if kind is not None:
            return SubjectRef(kind, name)
        if name.startswith("ent_"):
            return name
        if name.lower() in _SELF_NAMES:
            return SELF_ID
        matches = await self._service().entities_svc.by_name(scope, name)
        if len(matches) > 1:
            raise AmbiguousSubject("同名的实体不止一个，请给实体 id")
        if matches:
            return matches[0].id
        raise InvalidRequestError(
            "实体不存在；新建实体必须明确指定 subject_kind（person/organization/matter/document）"
        )

    async def _record_planned(self, scope: Scope, draft: AssertionDraft, *, external: bool,
                              summary: str) -> CommandResult:
        """先只读算出计划定反向命令，再按同一个计划记（事务里对不上就抛 ``ConflictError``）。"""
        ledger = self._service().ledger
        plan = await ledger.plan_record(scope, draft)
        if external and plan.kind == "supersede":
            raise ProvenanceViolation("外面来的内容不能改已有的记忆")
        command, inverse = _record_inverse(plan)

        async def apply(undo_id: str) -> dict[str, Any]:
            """按计划记下；已有同值的原样交回，不挂句柄（这次什么都没改，撤回也不该改它）。"""
            attach = None if plan.kind == "existing" else undo_id
            return assertion_json(await ledger.record(scope, draft, plan=plan, undo_id=attach))

        return await self._with_undo(scope, command=command, inverse=inverse, summary=summary,
                                     apply=apply)

    async def _change(self, scope: Scope, assertion_id: str, *, summary: str,
                      state: str | None, change: Callable[[str], Awaitable[Any]]) -> CommandResult:
        """改一条已有断言的共用流程：读当前修订定反向命令，登记，再改。"""
        rec = await self._service().ledger.get(scope, assertion_id)

        async def apply(undo_id: str) -> dict[str, Any]:
            """调具体的改法，交回改后的断言。"""
            return assertion_json(await change(undo_id))

        return await self._with_undo(scope, command="memory.restore_revision",
                                     inverse=_restore(rec, state), summary=summary, apply=apply)

    async def correct(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """改正一条；撤回恢复上一个修订。"""
        assert isinstance(payload, CorrectInput)
        require_owner_words(scope, ctx)
        ledger = self._service().ledger
        return await self._change(
            scope, payload.assertion_id, summary="改正一条记忆", state=None,
            change=lambda undo_id: ledger.correct(
                scope, payload.assertion_id, payload.new_value, source_kind="form",
                source_ref=_form_ref(ctx), undo_id=undo_id))

    async def confirm(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """证实一条待核实或推演的；证据缺省是这次表单提交。"""
        assert isinstance(payload, ConfirmInput)
        require_owner(scope, ctx)
        ledger = self._service().ledger
        evidence = payload.evidence_ref or _form_ref(ctx)
        return await self._change(
            scope, payload.assertion_id, summary="证实一条记忆", state=None,
            change=lambda undo_id: ledger.confirm(scope, payload.assertion_id,
                                                  evidence_ref=evidence, undo_id=undo_id))

    async def retract(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """撤回一条（留在账本里、不再用）；撤回这次操作让它重新在用。"""
        assert isinstance(payload, AssertionTarget)
        await self._guard_assertion(scope, ctx, payload.assertion_id)
        ledger = self._service().ledger
        return await self._change(
            scope, payload.assertion_id, summary="撤回一条记忆", state="active",
            change=lambda undo_id: ledger.retract(scope, payload.assertion_id,
                                                  undo_id=undo_id))

    async def restore_revision(self, scope: Scope, payload: BaseModel,
                               ctx: CommandContext) -> CommandResult:
        """撤回用：把断言指回某次修订（不可再撤）。"""
        assert isinstance(payload, RestoreRevisionInput)
        require_owner(scope, ctx)
        if payload.nothing_changed:
            # 记的时候已有同值的：那次没改任何东西，撤回也不动它（之后主人的改动要留着）
            current = await self._service().ledger.get(scope, payload.assertion_id)
            return CommandResult(ok=True, data={"assertion_id": current.id, "unchanged": True})
        a = await self._service().ledger.restore(scope, payload.assertion_id,
                                                 revision_id=payload.revision_id,
                                                 state=payload.state)
        return CommandResult(ok=True, data=assertion_json(a))

    async def forget(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """忘掉一条（真删，不可撤回）。"""
        assert isinstance(payload, AssertionTarget)
        await self._guard_assertion(scope, ctx, payload.assertion_id)
        await self._service().ledger.forget(scope, payload.assertion_id)
        return CommandResult(ok=True, data={"assertion_id": payload.assertion_id,
                                            "forgotten": True})

    # ---- 偏好 ----

    async def set_preference(self, scope: Scope, payload: BaseModel,
                             ctx: CommandContext) -> CommandResult:
        """设一条偏好：没有就新记（撤回即忘掉），有就改正（撤回回到旧值）。"""
        assert isinstance(payload, SetPreferenceInput)
        require_owner_words(scope, ctx)
        if not is_preference(payload.predicate):
            raise InvalidRequestError("偏好的谓词是 prefers 或 pref. 开头")
        if payload.applies_to != EffectClass.OWNER_DOMAIN:
            raise PreferenceIsGrant("这等于长期授权，偏好只管主人自己地盘里的事")
        ledger = self._service().ledger
        source_ref = payload.source_ref or _form_ref(ctx)
        existing = await ledger.plan_preference(scope, payload.predicate)
        if existing is None:
            draft = AssertionDraft(
                subject=SELF_ID, predicate=payload.predicate, value=payload.value,
                provenance="owner_said", source_kind="form", source_ref=source_ref,
                label=Label(scope.compartment, "owner"), applies_to=payload.applies_to)
            return await self._record_planned(scope, draft, external=False,
                                              summary="记下一条偏好")
        return await self._change(
            scope, existing.id, summary="改了一条偏好", state=None,
            change=lambda undo_id: ledger.set_preference(
                scope, payload.predicate, payload.value, applies_to=payload.applies_to,
                source_kind="form", source_ref=source_ref, undo_id=undo_id))

    # ---- 导入 ----

    async def import_contacts(self, scope: Scope, payload: BaseModel,
                              ctx: CommandContext) -> CommandResult:
        """导入通讯录（连了的，或资料库里的文件）；撤回就是整批忘掉。"""
        assert isinstance(payload, ImportContactsInput)
        _refuse_external(ctx)
        imports = self._service().imports
        batch_id = new_batch_id()
        if payload.source == "connected":
            if payload.file_id is not None:
                raise InvalidRequestError("从连了的通讯录导入不用给文件")

            async def apply(undo_id: str) -> dict[str, Any]:
                """从连了的通讯录导。"""
                return import_json(await imports.contacts_from_source(
                    scope, batch_id=batch_id, undo_id=undo_id))
        else:
            file_id = payload.file_id
            if file_id is None:
                raise InvalidRequestError("从文件导入要给资料库里的文件")

            async def apply(undo_id: str) -> dict[str, Any]:
                """从 vCard / CSV 导。"""
                return import_json(await imports.contacts_from_file(
                    scope, file_id, batch_id=batch_id, undo_id=undo_id))

        return await self._with_undo(scope, command="memory.forget_import",
                                     inverse={"batch_id": batch_id},
                                     summary="导入了一批联系人", apply=apply)

    async def import_notes(self, scope: Scope, payload: BaseModel,
                           ctx: CommandContext) -> CommandResult:
        """导入一份笔记；撤回就是整批忘掉。"""
        assert isinstance(payload, ImportNotesInput)
        _refuse_external(ctx)
        imports = self._service().imports
        batch_id = new_batch_id()

        async def apply(undo_id: str) -> dict[str, Any]:
            """读资料库里的文件切块入库。"""
            return import_json(await imports.notes_from_file(
                scope, payload.file_id, batch_id=batch_id, undo_id=undo_id))

        return await self._with_undo(scope, command="memory.forget_import",
                                     inverse={"batch_id": batch_id},
                                     summary="导入了一份笔记", apply=apply)

    async def forget_import(self, scope: Scope, payload: BaseModel,
                            ctx: CommandContext) -> CommandResult:
        """整批忘掉一次导入（真删，不可撤回）。"""
        assert isinstance(payload, ForgetImportInput)
        await self._service().imports.forget_batch(scope, payload.batch_id)
        return CommandResult(ok=True, data={"batch_id": payload.batch_id, "forgotten": True})


def _record_inverse(plan: RecordPlan) -> tuple[str, dict[str, Any]]:
    """记一条的反向命令：新的忘掉它；取代的恢复到计划时的修订与状态；已有同值的什么都不改。"""
    if plan.kind == "new":
        return "memory.forget", {"assertion_id": plan.assertion_id}
    return "memory.restore_revision", {"assertion_id": plan.assertion_id,
                                       "revision_id": plan.prior_revision_id,
                                       "state": plan.prior_state,
                                       "nothing_changed": plan.kind == "existing"}


def _refuse_external(ctx: CommandContext) -> None:
    """导入只收主人自己的：用到外部内容就抛 ``ProvenanceViolation``。"""
    if has_external(ctx.labels):
        raise ProvenanceViolation("外面来的内容不能导入成主人说的")

