"""关系版图的命令与查询（N5 设计稿第 4、5.10 节，契约稿第 13.1、13.2 节）：入参模型、「更多」人与关系一栏的
表单、查询结果的 JSON 形状。只在第二版的 ``relation_map`` 段生效时登记。

全部命令的效应都是 ``OWNER_DOMAIN``，标题也是交给闸门的摘要，只写动作，不含名字与值。
``memory.unlink`` 与 ``memory.reopen_contradiction`` 的「撤回用」字段是撤回句柄回放时填的，主人在表单里不用填。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.memory.domain.model import MAX_VALUE, stamp
from server.contexts.memory.domain.predicates import predicate_text
from server.kernel.commands import CommandSpec, QuerySpec
from server.kernel.errors import InvalidRequestError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from server.contexts.memory.api import Contradiction, Relation
    from server.contexts.memory.application import Provider
    from server.contexts.memory.application.map_commands import MapCommands
    from server.contexts.memory.application.service import MemoryService
    from server.kernel.commands import Change
    from server.kernel.scope import Scope

__all__ = ["LinkInput", "ReopenInput", "ResolveInput", "UnlinkInput", "contradiction_json",
           "map_command_specs", "map_query_specs", "relation_json"]

SECTION = "people"
ENTITY_REF = "memory.entity"
ASSERTION_REF = "memory.assertion"


def _text(zh: str, en: str) -> dict[str, Any]:
    """字段文案。"""
    return {"label": {"zh": zh, "en": en}}


def _ref(zh: str, en: str, ref: str) -> dict[str, Any]:
    """引用控件的文案与集合名。"""
    return {"label": {"zh": zh, "en": en}, "ref": ref}
_FORBID = ConfigDict(extra="forbid")


class LinkInput(BaseModel):
    """连上两个人或事：``rel.*`` 关系，落成一条断言加一条边。"""

    model_config = _FORBID
    subject_id: str = Field(min_length=1, max_length=64,
                            json_schema_extra=_ref("一头", "One side", ENTITY_REF))
    predicate: str = Field(pattern=r"^rel\.[a-z0-9_.]+$", max_length=64,
                           json_schema_extra=_text("关系（如 rel.colleague）",
                                                   "Relation (e.g. rel.colleague)"))
    object_id: str = Field(min_length=1, max_length=64,
                           json_schema_extra=_ref("另一头", "Other side", ENTITY_REF))
    note: str | None = Field(default=None, max_length=MAX_VALUE,
                             json_schema_extra=_text("备注（可选）", "Note (optional)"))


class UnlinkInput(BaseModel):
    """断开一条关系。"""

    model_config = _FORBID
    relation_id: str = Field(min_length=1, max_length=64,
                             json_schema_extra=_ref("哪一条关系", "Which link", "memory.relation"))
    assertion_id: str | None = Field(default=None, max_length=64, json_schema_extra=_text(
        "撤回用，不用填", "For undo only"))
    note_assertion_id: str | None = Field(default=None, max_length=64, json_schema_extra=_text(
        "撤回用，不用填", "For undo only"))


class ResolveInput(BaseModel):
    """处理一处说法对不上：留哪一条，或两种说法都对。"""

    model_config = _FORBID
    contradiction_id: str = Field(min_length=1, max_length=64, json_schema_extra=_ref(
        "哪一处", "Which one", "memory.contradiction"))
    keep_assertion_id: str | None = Field(default=None, max_length=64, json_schema_extra=_ref(
        "留哪一条（不填表示两种说法都对）", "Keep which (empty: both are right)", ASSERTION_REF))


class ReopenInput(BaseModel):
    """撤回一次裁决（撤回用的反向命令）：恢复撤掉的断言，或取消「都对」。"""

    model_config = _FORBID
    contradiction_id: str = Field(min_length=1, max_length=64, json_schema_extra=_ref(
        "哪一处", "Which one", "memory.contradiction"))
    restore: str = Field(default="", max_length=4000, pattern=r"^([A-Za-z0-9_]+@[A-Za-z0-9_]+,?)*$",
                         json_schema_extra=_text("撤回用，不用填", "For undo only"))
    """要恢复的断言：``断言 id@修订 id``，逗号分开。"""


class RelatedParams(BaseModel):
    """查询 ``memory.related`` 的参数。"""

    model_config = _FORBID
    entity_id: str | None = None
    q: str | None = Field(default=None, max_length=MAX_VALUE)
    hops: int = Field(default=2, ge=1, le=3)
    limit: int = Field(default=20, ge=1, le=100)


class ContradictionsParams(BaseModel):
    """查询 ``memory.contradictions`` 的参数。"""

    model_config = _FORBID
    subject: str | None = None
    state: Literal["open", "resolved", "all"] = "open"


class NoParams(BaseModel):
    """没有参数。"""

    model_config = _FORBID


def relation_json(r: Relation) -> dict[str, Any]:
    """``RelationView``：``Relation`` 的字段，标签只给可信度。"""
    return {"subject_id": r.subject_id, "subject_name": r.subject_name,
            "predicate": r.predicate, "predicate_text": _pred(r.predicate),
            "object_id": r.object_id, "object_name": r.object_name,
            "assertion_ids": list(r.assertion_ids), "provenance": r.provenance, "hops": r.hops,
            "label": {"trust": r.label.trust}, "relation_id": r.relation_id}


def _pred(predicate: str) -> str:
    """谓词的中文名（提及边是「提到」）。"""
    return "提到" if predicate == "mentions" else predicate_text(predicate)


def contradiction_json(c: Contradiction, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """``ContradictionView``：``Contradiction`` 的字段加每条断言的 id、值、出处、记录时间。"""
    return {"id": c.id, "subject_id": c.subject_id, "subject_name": c.subject_name,
            "predicate": c.predicate, "predicate_text": predicate_text(c.predicate),
            "assertion_ids": list(c.assertion_ids), "values": list(c.values),
            "found_at": stamp(c.found_at), "state": c.state,
            "kept_assertion_id": c.kept_assertion_id, "label": {"trust": c.label.trust},
            "assertions": rows}


def _spec(name: str, model: type[BaseModel], handler: Any, title: tuple[str, str],
          change: Change, *, undoable: bool, list_query: str) -> CommandSpec:
    """一条本线命令：人与关系一栏、主人地盘。"""
    form = replace(form_from_model(model, section=SECTION), list_query=list_query)
    return CommandSpec(name=name, input_model=model, handler=handler, form=form,
                       effect=EffectClass.OWNER_DOMAIN, change=change, undoable=undoable,
                       title={"zh": title[0], "en": title[1]})


def map_command_specs(c: MapCommands) -> list[CommandSpec]:
    """四条命令（含撤回裁决用的反向命令）。"""
    return [
        _spec("memory.link", LinkInput, c.link, ("连上两个人或事的关系", "Link two people"),
              "create", undoable=True, list_query="memory.related"),
        _spec("memory.unlink", UnlinkInput, c.unlink, ("断开一条关系", "Unlink"),
              "delete", undoable=False, list_query="memory.related"),
        _spec("memory.resolve_contradiction", ResolveInput, c.resolve,
              ("处理说法对不上的地方", "Resolve a contradiction"), "modify", undoable=True,
              list_query="memory.contradictions"),
        _spec("memory.reopen_contradiction", ReopenInput, c.reopen,
              ("撤回一次裁决", "Undo a resolution"), "modify", undoable=False,
              list_query="memory.contradictions"),
    ]


def map_query_specs(service: Provider[MemoryService]) -> list[QuerySpec]:
    """三条查询。"""

    async def related(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """关联与这时的语义检索方式。"""
        assert isinstance(params, RelatedParams)
        svc = service()
        try:
            rels = await svc.related(scope, entity_id=params.entity_id, text=params.q,
                                     hops=params.hops, limit=params.limit)
        except ValueError as exc:
            raise InvalidRequestError(str(exc)) from exc
        return {"relations": [relation_json(r) for r in rels],
                "semantic": await svc.semantic_mode(scope)}

    async def contradictions(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """矛盾与各条说法。"""
        assert isinstance(params, ContradictionsParams)
        svc = service()
        out: list[dict[str, Any]] = []
        for c in await svc.contradictions(scope, subject=params.subject, state=params.state):
            rows = []
            for assertion_id in c.assertion_ids:
                rec = await svc.ledger.get(scope, assertion_id)
                rows.append({"id": rec.id, "value": rec.current.value,
                             "provenance": rec.current.provenance,
                             "recorded_at": stamp(rec.current.recorded_at)})
            out.append(contradiction_json(c, rows))
        return {"contradictions": out}

    async def semantic_status(scope: Scope, params: BaseModel) -> dict[str, Any]:
        """语义检索为什么开着或没开。"""
        return await service().semantic_status(scope)

    return [
        QuerySpec(name="memory.related", params_model=RelatedParams, handler=related),
        QuerySpec(name="memory.contradictions", params_model=ContradictionsParams,
                  handler=contradictions),
        QuerySpec(name="memory.semantic_status", params_model=NoParams,
                  handler=semantic_status),
    ]
