"""记忆的命令与查询：入参模型、「更多」里人与关系一栏的表单、查询结果的 JSON 形状。

命令的表单由入参模型导出（红线 8：模型关着也能在「更多」里看、改、忘、合并）；全部命令的效应都是
``OWNER_DOMAIN``。命令标题也是交给闸门的摘要，所以只写动作，不含值与名字。

声明 ``change="create"`` 的命令（建实体、记一条、两种导入）入参里**没有**新记录的 id：id 一律由
处理函数生成。闸门 R1 只拦含外部内容的修改与删除，「新建」若能按调用方给的 id 写，就能绕过它
覆盖已有记录。入参模型都 ``extra="forbid"``，多带字段直接校验不过。
"""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime  # noqa: TC003 —— pydantic 运行时要解析注解
from typing import TYPE_CHECKING, Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from server.contexts.memory.api import Provenance  # noqa: TC001 —— pydantic 运行时要解析注解
from server.contexts.memory.domain.model import (
    MAX_VALUE,
    SourceKind,  # noqa: TC001 —— pydantic 运行时要解析注解
    stamp,
)
from server.contexts.memory.domain.predicates import predicate_text
from server.kernel.commands import CommandSpec, QuerySpec
from server.kernel.errors import NotFoundError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.memory.api import Assertion, Entity
    from server.contexts.memory.application import Provider
    from server.contexts.memory.application.commands import MemoryCommands
    from server.contexts.memory.application.imports import ImportResult
    from server.contexts.memory.application.service import MemoryService
    from server.contexts.memory.domain.model import Revision
    from server.kernel.commands import Change, CommandContext, CommandResult
    from server.kernel.scope import Label, Scope

__all__ = [
    "AssertionTarget", "ConfirmInput", "CorrectInput", "CreateEntityInput", "EntityTarget",
    "ForgetImportInput", "ImportContactsInput", "ImportNotesInput", "MergeInput",
    "ReclassifyEntityInput", "RecordInput", "RestoreEntityInput", "RestoreRevisionInput",
    "SetPreferenceInput", "UpdateEntityInput", "assertion_json", "command_specs", "entity_json",
    "import_json", "query_specs", "revision_json",
]

SECTION = "people"
ENTITY_REF = "memory.entity"
ASSERTION_REF = "memory.assertion"
ENTITY_ASSERTIONS = 500
"""``memory.entity`` 查询最多带多少条在用断言。"""
CANNOT_UNDO_ZH = "忘掉就是删干净，不能撤回"
CANNOT_UNDO_EN = "forgetting erases it for good; cannot be undone"

_FORBID = ConfigDict(extra="forbid")


def _text(zh: str, en: str) -> dict[str, Any]:
    """字段文案。"""
    return {"label": {"zh": zh, "en": en}}


def _ref(zh: str, en: str, ref: str) -> dict[str, Any]:
    """引用控件的文案与集合名。"""
    return {"label": {"zh": zh, "en": en}, "ref": ref}


# ---- 命令的入参 ----


class CreateEntityInput(BaseModel):
    """建一个人、组织、事项或文档（id 由处理函数生成）。"""

    model_config = _FORBID

    kind: Literal["person", "organization", "matter", "document"] = Field(
        json_schema_extra=_text("种类", "Kind"))
    name: str = Field(json_schema_extra=_text("名字", "Name"))
    aliases: str = Field("", json_schema_extra=_text("别名（逗号分隔）",
                                                     "Aliases (comma-separated)"))
    matter_ref: str | None = Field(None, json_schema_extra=_text("日程里的事项",
                                                                 "Matter in agenda"))
    file_ref: str | None = Field(None, json_schema_extra=_text("资料库里的文件",
                                                               "File in vault"))


class UpdateEntityInput(BaseModel):
    """改名字或别名；没给的不改。"""

    model_config = _FORBID

    entity_id: str = Field(json_schema_extra=_ref("人或事", "Person or matter", ENTITY_REF))
    name: str | None = Field(None, json_schema_extra=_text("新名字", "New name"))
    aliases: str | None = Field(None, json_schema_extra=_text("别名（逗号分隔，整组替换）",
                                                              "Aliases (comma-separated)"))


class ReclassifyEntityInput(BaseModel):
    """调整实体种类，可选同步改名及关联的事项/文件引用。"""

    model_config = _FORBID

    entity_id: str = Field(json_schema_extra=_ref("实体", "Entity", ENTITY_REF))
    kind: Literal["person", "organization", "matter", "document"] = Field(
        json_schema_extra=_text("新种类", "New kind"))
    name: str | None = Field(None, json_schema_extra=_text("新名字", "New name"))
    matter_ref: str | None = Field(None, json_schema_extra=_text("关联事项", "Linked matter"))
    file_ref: str | None = Field(None, json_schema_extra=_text("关联文件", "Linked file"))


class MergeInput(BaseModel):
    """把重复的并进保留的那个。"""

    model_config = _FORBID

    keep_id: str = Field(json_schema_extra=_ref("保留的", "Keep", ENTITY_REF))
    merge_id: str = Field(json_schema_extra=_ref("并进去的", "Merge in", ENTITY_REF))


class EntityTarget(BaseModel):
    """只指一个实体的入参（拆开、忘掉实体）。"""

    model_config = _FORBID

    entity_id: str = Field(json_schema_extra=_ref("人或事", "Person or matter", ENTITY_REF))


class RecordInput(BaseModel):
    """记一条断言（断言 id 由处理函数生成）。

    ``subject`` 是实体 id（``ent_`` 开头）或 ``self``；其余当名字：给了 ``subject_kind`` 按那一种找或新建，
    没给时只匹配已有唯一实体，找不到必须显式给出 ``subject_kind``（不再以 ``person`` 兜底）。
    ``predicate`` 可以随手写（「公司」「role」），处理函数用 ``normalize_predicate`` 归到谓词表，
    归不上的记成 ``note.<原文>``。
    """

    model_config = _FORBID

    subject: str = Field(json_schema_extra=_text("关于谁（实体或名字）", "About whom"))
    subject_kind: Literal["self", "person", "organization", "matter", "document"] | None = Field(
        None, json_schema_extra=_text("按名字找时的种类", "Kind when given a name"))
    predicate: str = Field(json_schema_extra=_text("哪一种事（谓词）", "Predicate"))
    value: str = Field(max_length=MAX_VALUE, json_schema_extra=_text("内容", "Value"))
    provenance: Provenance = Field("owner_said", json_schema_extra=_text("出处", "Provenance"))
    source_kind: SourceKind | None = Field(None, json_schema_extra=_text("来源种类",
                                                                         "Source kind"))
    source_ref: str | None = Field(None, json_schema_extra=_text("来源引用", "Source"))
    confidence: float = Field(1.0, ge=0.0, le=1.0,
                              json_schema_extra=_text("置信度", "Confidence"))
    valid_from: datetime | None = Field(None, json_schema_extra=_text("起", "Valid from"))
    valid_to: datetime | None = Field(None, json_schema_extra=_text("止", "Valid to"))


class CorrectInput(BaseModel):
    """改正一条（入参名与 ``MemoryApi.correct`` 一致；也收 ``value``，与 ``PATCH /v2/memory`` 的体一致）。"""

    model_config = _FORBID

    assertion_id: str = Field(json_schema_extra=_ref("哪一条", "Which", ASSERTION_REF))
    new_value: str = Field(max_length=MAX_VALUE,
                           validation_alias=AliasChoices("new_value", "value"),
                           json_schema_extra=_text("改成", "New value"))


class ConfirmInput(BaseModel):
    """证实一条待核实或推演的。"""

    model_config = _FORBID

    assertion_id: str = Field(json_schema_extra=_ref("哪一条", "Which", ASSERTION_REF))
    evidence_ref: str | None = Field(None, json_schema_extra=_text("证据", "Evidence"))


class AssertionTarget(BaseModel):
    """只指一条断言的入参（撤回、忘掉；与 ``MemoryApi.forget`` 一致）。"""

    model_config = _FORBID

    assertion_id: str = Field(json_schema_extra=_ref("哪一条", "Which", ASSERTION_REF))


class SetPreferenceInput(BaseModel):
    """设一条偏好；只管主人自己地盘里的事。"""

    model_config = _FORBID

    predicate: str = Field(json_schema_extra=_text("哪种偏好（pref. 开头）",
                                                   "Preference (pref.*)"))
    value: str = Field(max_length=MAX_VALUE, json_schema_extra=_text("内容", "Value"))
    applies_to: EffectClass = Field(EffectClass.OWNER_DOMAIN,
                                    json_schema_extra=_text("管哪类动作", "Applies to"))
    source_ref: str | None = Field(None, json_schema_extra=_text("来源引用", "Source"))


class ImportContactsInput(BaseModel):
    """导入通讯录：连了的，或资料库里的 vCard / CSV（批 id 由处理函数生成）。"""

    model_config = _FORBID

    source: Literal["connected", "file"] = Field(json_schema_extra=_text("从哪导", "From"))
    file_id: str | None = Field(None, json_schema_extra=_text("资料库里的文件", "File"))


class ImportNotesInput(BaseModel):
    """导入资料库里的 TXT / Markdown 笔记（批 id 由处理函数生成）。"""

    model_config = _FORBID

    file_id: str = Field(json_schema_extra=_text("资料库里的文件", "File"))


class RestoreRevisionInput(BaseModel):
    """撤回用：把断言指回它自己的某次修订。"""

    model_config = _FORBID

    assertion_id: str = Field(json_schema_extra=_ref("哪一条", "Which", ASSERTION_REF))
    revision_id: str = Field(json_schema_extra=_text("哪次修订", "Revision"))
    state: Literal["active", "retracted"] = Field(json_schema_extra=_text("状态", "State"))
    nothing_changed: bool = Field(False, json_schema_extra=_text(
        "记的时候已有同值的（撤回什么都不改）", "Nothing changed when recorded"))


class RestoreEntityInput(BaseModel):
    """撤回用：把实体的名字、别名、种类、引用与状态还原。"""

    model_config = _FORBID

    entity_id: str = Field(json_schema_extra=_ref("人或事", "Person or matter", ENTITY_REF))
    name: str = Field(json_schema_extra=_text("名字", "Name"))
    aliases: str = Field("", json_schema_extra=_text("别名（逗号分隔）",
                                                     "Aliases (comma-separated)"))
    kind: Literal["person", "organization", "matter", "document"] | None = Field(
        None, json_schema_extra=_text("种类", "Kind"))
    matter_ref: str | None = Field(None, json_schema_extra=_text("关联事项", "Linked matter"))
    file_ref: str | None = Field(None, json_schema_extra=_text("关联文件", "Linked file"))
    state: Literal["active", "inactive"] | None = Field(
        None, json_schema_extra=_text("状态", "State"))
    restore_refs: bool = Field(False, json_schema_extra=_text("一并还原引用", "Restore refs"))


class ForgetImportInput(BaseModel):
    """撤回导入用：整批忘掉。"""

    model_config = _FORBID

    batch_id: str = Field(json_schema_extra=_text("导入批", "Import batch"))


# ---- 查询的参数 ----


class FindParams(BaseModel):
    """``memory.find`` 的参数。"""

    subject: str | None = None
    text: str | None = None
    limit: int = Field(20, ge=1, le=200)
    include_inactive: bool = False


class EntitiesParams(BaseModel):
    """``memory.entities`` 的参数。"""

    kind: Literal["self", "person", "organization", "matter", "document"] | None = None
    q: str | None = None
    limit: int = Field(20, ge=1, le=200)
    include_inactive: bool = False


class EntityParams(BaseModel):
    """``memory.entity`` 的参数。"""

    entity_id: str


class HistoryParams(BaseModel):
    """``memory.history`` 的参数。"""

    assertion_id: str


class NotesParams(BaseModel):
    """``memory.notes`` 的参数。"""

    q: str
    limit: int = Field(10, ge=1, le=50)


class NoParams(BaseModel):
    """不带参数的查询。"""


# ---- 结果的 JSON 形状 ----


def _label_json(label: Label) -> dict[str, str]:
    """标签只给可信度与敏感度（隔间是作用域的事）。"""
    return {"trust": label.trust, "sensitivity": label.sensitivity}


def _time(dt: datetime | None) -> str | None:
    """时间写成 UTC 的 ISO 串。"""
    return None if dt is None else stamp(dt)


def assertion_json(a: Assertion) -> dict[str, Any]:
    """一条断言转成可直接转 JSON 的字典；主语是实体 id（或名字引用）。"""
    subject: Any = a.subject if isinstance(a.subject, str) else {
        "kind": a.subject.kind, "name": a.subject.name}
    return {
        "id": a.id, "subject": subject, "predicate": a.predicate,
        "predicate_text": predicate_text(a.predicate), "value": a.value,
        "provenance": a.provenance, "source_kind": a.source_kind, "source_ref": a.source_ref,
        "confidence": a.confidence, "recorded_at": _time(a.recorded_at), "state": a.state,
        "revision_id": a.revision_id, "label": _label_json(a.label),
        "valid_from": _time(a.valid_from), "valid_to": _time(a.valid_to),
        "applies_to": None if a.applies_to is None else a.applies_to.value,
    }


def revision_json(r: Revision) -> dict[str, Any]:
    """一次修订转成字典。"""
    return {
        "id": r.id, "assertion_id": r.assertion_id, "subject": r.subject_id,
        "predicate": r.predicate, "predicate_text": predicate_text(r.predicate),
        "value": r.value, "provenance": r.provenance, "source_kind": r.source_kind,
        "source_ref": r.source_ref, "confidence": r.confidence,
        "recorded_at": _time(r.recorded_at), "label": _label_json(r.label),
    }


def entity_json(e: Entity) -> dict[str, Any]:
    """一个实体转成字典。"""
    return {
        "id": e.id, "kind": e.kind, "name": e.name, "aliases": list(e.aliases),
        "state": e.state, "matter_ref": e.matter_ref, "file_ref": e.file_ref,
        "label": _label_json(e.label),
    }


def import_json(r: ImportResult) -> dict[str, Any]:
    """一批导入的计数转成字典。"""
    return asdict(r)


# ---- 登记 ----

type _Handler = Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]]


def _spec(name: str, model: type[BaseModel], handler: _Handler, title: tuple[str, str],
          change: Change, *, undoable: bool = True, list_query: str | None = None) -> CommandSpec:
    """一条本线命令：人与关系一栏、主人地盘。"""
    form = form_from_model(model, section=SECTION)
    if list_query is not None:
        form = replace(form, list_query=list_query)
    return CommandSpec(name=name, input_model=model, handler=handler, form=form,
                       effect=EffectClass.OWNER_DOMAIN, change=change, undoable=undoable,
                       title={"zh": title[0], "en": title[1]})


def command_specs(commands: MemoryCommands) -> list[CommandSpec]:
    """本线全部命令（含撤回用的三条反向命令）。"""
    c = commands
    forget_zh, forget_en = f"（{CANNOT_UNDO_ZH}）", f" ({CANNOT_UNDO_EN})"
    return [
        _spec("memory.create_entity", CreateEntityInput, c.create_entity,
              ("记下一个人或一件事", "Add a person or matter"), "create",
              list_query="memory.entities"),
        _spec("memory.update_entity", UpdateEntityInput, c.update_entity,
              ("改名字或别名", "Rename"), "modify", list_query="memory.entities"),
        _spec("memory.reclassify_entity", ReclassifyEntityInput, c.reclassify_entity,
              ("调整实体种类", "Reclassify entity"), "modify", list_query="memory.entities"),
        _spec("memory.deactivate_entity", EntityTarget, c.deactivate_entity,
              ("停用实体", "Deactivate entity"), "modify", list_query="memory.entities"),
        _spec("memory.reactivate_entity", EntityTarget, c.reactivate_entity,
              ("恢复实体", "Reactivate entity"), "modify", list_query="memory.entities"),
        _spec("memory.merge_entities", MergeInput, c.merge_entities,
              ("合并重复的", "Merge duplicates"), "modify", list_query="memory.entities"),
        _spec("memory.unmerge_entities", EntityTarget, c.unmerge_entities,
              ("把合并的拆开", "Split a merge"), "modify", undoable=False,
              list_query="memory.entities"),
        _spec("memory.record", RecordInput, c.record,
              ("记下一条关于某人的事", "Remember a fact"), "create", list_query="memory.find"),
        _spec("memory.correct", CorrectInput, c.correct,
              ("改正一条记忆", "Correct a memory"), "modify", list_query="memory.find"),
        _spec("memory.confirm", ConfirmInput, c.confirm,
              ("证实一条记忆", "Confirm a memory"), "modify", list_query="memory.find"),
        _spec("memory.retract", AssertionTarget, c.retract,
              ("这条不对，撤回它", "Retract a memory"), "modify", list_query="memory.find"),
        _spec("memory.forget", AssertionTarget, c.forget,
              ("忘掉一条记忆" + forget_zh, "Forget a memory" + forget_en), "delete",
              undoable=False, list_query="memory.find"),
        _spec("memory.forget_entity", EntityTarget, c.forget_entity,
              ("忘掉一个人或事及其全部记忆" + forget_zh,
               "Forget a person or matter" + forget_en), "delete", undoable=False,
              list_query="memory.entities"),
        _spec("memory.set_preference", SetPreferenceInput, c.set_preference,
              ("记下一条偏好", "Set a preference"), "modify", list_query="memory.preferences"),
        _spec("memory.import_contacts", ImportContactsInput, c.import_contacts,
              ("导入通讯录", "Import contacts"), "create", list_query="memory.entities"),
        _spec("memory.import_notes", ImportNotesInput, c.import_notes,
              ("导入笔记", "Import notes"), "create"),
        _spec("memory.restore_revision", RestoreRevisionInput, c.restore_revision,
              ("恢复一条记忆的旧版本", "Restore an earlier version"), "modify",
              undoable=False, list_query="memory.find"),
        _spec("memory.restore_entity", RestoreEntityInput, c.restore_entity,
              ("还原名字与别名", "Restore name and aliases"), "modify", undoable=False,
              list_query="memory.entities"),
        _spec("memory.forget_import", ForgetImportInput, c.forget_import,
              ("忘掉一批导入" + forget_zh, "Forget an import" + forget_en), "delete",
              undoable=False),
    ]


def query_specs(service: Provider[MemoryService]) -> list[QuerySpec]:
    """本线六条查询；结果都是可直接转 JSON 的字典。"""

    async def find(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """按主语与文字找断言。"""
        assert isinstance(params, FindParams)
        rows = await service().find(scope, subject=params.subject, text=params.text,
                                    limit=params.limit, include_inactive=params.include_inactive)
        return {"assertions": [assertion_json(a) for a in rows]}

    async def entities(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """按种类与名字找实体。"""
        assert isinstance(params, EntitiesParams)
        rows = await service().entities(
            scope, kind=params.kind, q=params.q, limit=params.limit,
            include_inactive=params.include_inactive)
        return {"entities": [entity_json(e) for e in rows]}

    async def entity(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """一个实体与它在用的断言；没有抛 ``NotFoundError``。"""
        assert isinstance(params, EntityParams)
        found = await service().entity(scope, params.entity_id)
        if found is None:
            raise NotFoundError("实体不存在")
        rows = await service().find(scope, subject=found.id, limit=ENTITY_ASSERTIONS)
        return {"entity": entity_json(found), "assertions": [assertion_json(a) for a in rows]}

    async def preferences(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """主人在用的偏好。"""
        return {"preferences": [assertion_json(a) for a in await service().preferences(scope)]}

    async def notes(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """搜导入的笔记。"""
        assert isinstance(params, NotesParams)
        hits = await service().imports.search_notes(scope, params.q, limit=params.limit)
        return {"notes": [asdict(h) for h in hits]}

    async def history(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """一条断言的全部修订，旧的在前。"""
        assert isinstance(params, HistoryParams)
        revisions = await service().ledger.history(scope, params.assertion_id)
        return {"assertion_id": params.assertion_id,
                "revisions": [revision_json(r) for r in revisions]}

    return [
        QuerySpec(name="memory.find", params_model=FindParams, handler=find),
        QuerySpec(name="memory.entities", params_model=EntitiesParams, handler=entities),
        QuerySpec(name="memory.entity", params_model=EntityParams, handler=entity),
        QuerySpec(name="memory.preferences", params_model=NoParams, handler=preferences),
        QuerySpec(name="memory.notes", params_model=NotesParams, handler=notes),
        QuerySpec(name="memory.history", params_model=HistoryParams, handler=history),
    ]
