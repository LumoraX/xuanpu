"""关系版图命令的处理函数（N5 设计稿 5.10，契约稿第 13.2 节）。

- ``memory.link``（主人、管家）：落成一条 ``rel.*`` 断言（边由投影在同一事务里连上）；外面来的内容引出的
  不连。撤回是 ``memory.unlink`` 带上这次记下的断言 id：忘掉它（同 L7「记一条」的撤回）。
- ``memory.unlink``（只许主人）：推演边标成断开（不再推出来）；主人或管家连的边撤回撑起它的断言。
- ``memory.resolve_contradiction``（只许主人）：留一条 → 其余撤回；不留 → 「两种说法都对」，记下那组值。
  撤回这次裁决是 ``memory.reopen_contradiction``：恢复撤掉的断言（矛盾随之重开），或取消「都对」。

只许主人的命令在拒绝清单里（契约稿第 12.3 节），处理函数另外自查（双保险）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

import anyio

from server.contexts.memory.api import AssertionDraft, ProvenanceViolation
from server.contexts.memory.application._owner_gate import has_external, record_label
from server.contexts.memory.application.commands import _record_inverse
from server.contexts.memory.domain.relations import relation_id
from server.contexts.memory.events import RelationUnlinked
from server.contexts.memory.forms_map import LinkInput, ReopenInput, ResolveInput, UnlinkInput
from server.kernel.commands import CommandResult
from server.kernel.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PermissionDeniedError,
)
from server.kernel.gate.ports import Origin
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from pydantic import BaseModel

    from server.contexts.memory.adapters.map_docs import ContradictionDoc
    from server.contexts.memory.api import Provenance
    from server.contexts.memory.application import Provider
    from server.contexts.memory.application.projection import MapProjection
    from server.contexts.memory.application.service import MemoryService
    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

__all__ = ["MapCommands"]


def _owner_only(scope: Scope, ctx: CommandContext) -> None:
    """只许主人本人（或来源是主人自己说的、数据都是主人可信度）。"""
    actor = scope.actor
    owner = actor.kind == "owner" and actor.id == scope.owner_id
    if not owner and ctx.origin != Origin.OWNER_SAID:
        raise PermissionDeniedError("只有主人能断开关系、处理说法对不上的地方")
    if record_label(scope, ctx.labels).trust != "owner":
        raise PermissionDeniedError("外面来的内容不能替主人做这个决定")


class MapCommands:
    """四条命令；服务与撤回登记处延迟取。"""

    def __init__(self, *, service: Provider[MemoryService],
                 undo: Provider[UndoRegistry]) -> None:
        """注入记忆服务（投影须开着）与撤回登记处。"""
        self._service = service
        self._undo = undo

    def _projection(self) -> MapProjection:
        """投影；段没开却登记了命令是组合写错了。"""
        projection = self._service().projection
        if projection is None:
            raise RuntimeError("关系版图的命令要投影开着")
        return projection

    async def _with_undo(self, scope: Scope, *, command: str, inverse: Mapping[str, Any],
                         summary: str,
                         apply: Callable[[str], Awaitable[dict[str, Any]]]) -> CommandResult:
        """先登记撤回拿句柄，再改；改的时候抛错（含取消）就丢掉句柄，原样抛。"""
        undo = self._undo()
        handle = await undo.register(scope, command=command, inverse=inverse, summary=summary)
        try:
            data = await apply(handle.undo_id)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await undo.discard(scope, handle.undo_id)
            raise
        return CommandResult(ok=True, data=data, undo=handle)

    # ---- 连 ----

    async def link(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """连上两个人或事。"""
        assert isinstance(payload, LinkInput)
        if has_external(ctx.labels):
            raise ProvenanceViolation("外面来的内容不能替主人连关系")
        svc = self._service()
        subject = await svc.entities_svc.require(scope, payload.subject_id)
        obj = await svc.entities_svc.require(scope, payload.object_id)
        if subject.id == obj.id:
            raise InvalidRequestError("不能把一个人和自己连起来")
        label = record_label(scope, ctx.labels)
        provenance: Provenance = "owner_said" if label.trust == "owner" else "inferred"
        label = label if label.trust == "owner" else Label(label.compartment, "inferred",
                                                          label.sensitivity)
        draft = AssertionDraft(subject=subject.id, predicate=payload.predicate, value=obj.id,
                               provenance=provenance, source_kind="form",
                               source_ref=f"form:{ctx.decision_id}", label=label)
        note = None if payload.note is None else replace(
            draft, predicate="note.关系", value=payload.note)
        plan = await svc.ledger.plan_record(scope, draft)
        note_plan = None if note is None else await svc.ledger.plan_record(scope, note)
        rid = relation_id(subject.id, payload.predicate, obj.id)
        if plan.kind == "new":
            command, inverse = "memory.unlink", {
                "relation_id": rid, "assertion_id": plan.assertion_id,
                "note_assertion_id": None if note_plan is None or note_plan.kind != "new"
                else note_plan.assertion_id}
        else:
            command, inverse = _record_inverse(plan)

        async def apply(undo_id: str) -> dict[str, Any]:
            """按计划记下断言（与备注）。"""
            attach = None if plan.kind == "existing" else undo_id
            rec = await svc.ledger.record(scope, draft, plan=plan, undo_id=attach)
            if note is not None and note_plan is not None:
                await svc.ledger.record(scope, note, plan=note_plan,
                                        undo_id=None if note_plan.kind == "existing" else undo_id)
            return {"relation_id": rid, "assertion_id": rec.id}

        return await self._with_undo(scope, command=command, inverse=inverse,
                                     summary="连上两个人或事的关系", apply=apply)

    # ---- 断 ----

    async def unlink(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """断开一条关系（见模块说明）。"""
        assert isinstance(payload, UnlinkInput)
        _owner_only(scope, ctx)
        svc, projection = self._service(), self._projection()
        if payload.assertion_id is not None:
            # 撤回「连上」：忘掉那次记下的断言（与备注），边由投影跟着拿掉
            for assertion_id in (payload.assertion_id, payload.note_assertion_id):
                if assertion_id is not None and await self._exists(scope, assertion_id):
                    await svc.ledger.forget(scope, assertion_id)
            return CommandResult(ok=True, data={"relation_id": payload.relation_id,
                                                "unlinked": True})
        edge = await projection.maps.edge(svc.ledger_store(), scope, payload.relation_id)
        if edge is None:
            raise NotFoundError("没有这条关系")
        if edge.by == "derived":
            async with svc.storage().unit_of_work(scope) as uow:
                await projection.maps.put_edge(uow, scope, replace(edge, state="suppressed"))
                uow.events.append("memory.RelationUnlinked", RelationUnlinked(
                    relation_id=edge.id).model_dump(mode="json"), label=edge.label)
            return CommandResult(ok=True, data={"relation_id": edge.id, "unlinked": True})
        retracted = []
        for assertion_id in edge.assertion_ids:
            rec = await svc.ledger.get(scope, assertion_id)
            if rec.state == "active":
                await svc.ledger.retract(scope, assertion_id)
                retracted.append(assertion_id)
        return CommandResult(ok=True, data={"relation_id": edge.id, "unlinked": True,
                                            "retracted": retracted})

    async def _exists(self, scope: Scope, assertion_id: str) -> bool:
        """这条断言还在不在（已忘掉的不再忘）。"""
        try:
            await self._service().ledger.get(scope, assertion_id)
        except NotFoundError:
            return False
        return True

    # ---- 裁决 ----

    async def _open(self, scope: Scope, contradiction_id: str) -> ContradictionDoc:
        """读一处在开的矛盾；没有 404，已了结 409。"""
        projection = self._projection()
        doc = await projection.maps.contradiction(self._service().ledger_store(), scope,
                                                  contradiction_id)
        if doc is None:
            raise NotFoundError("没有这处矛盾")
        if doc.state != "open":
            raise ConflictError("这处矛盾已经处理过了")
        return doc

    async def resolve(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """留一条（其余撤回）或两种说法都对。"""
        assert isinstance(payload, ResolveInput)
        _owner_only(scope, ctx)
        svc, projection = self._service(), self._projection()
        doc = await self._open(scope, payload.contradiction_id)
        keep = payload.keep_assertion_id
        if keep is not None and keep not in doc.assertion_ids:
            raise InvalidRequestError("留的那条不在这处矛盾里")
        others = [] if keep is None else [i for i in doc.assertion_ids if i != keep]
        restore = []
        for assertion_id in others:
            rec = await svc.ledger.get(scope, assertion_id)
            if rec.state == "active":
                restore.append({"assertion_id": rec.id, "revision_id": rec.current.id})

        async def apply(undo_id: str) -> dict[str, Any]:
            """同一个事务里撤回其余，或记下「都对」：要么都成，要么都不成。"""
            async with svc.storage().unit_of_work(scope) as uow:
                if keep is None:
                    await projection.contradictions.dismiss(uow, scope, doc)
                for item in restore:
                    await svc.ledger.retract_in(uow, scope, item["assertion_id"],
                                                undo_id=undo_id)
            return {"contradiction_id": doc.id, "kept_assertion_id": keep,
                    "retracted": [item["assertion_id"] for item in restore]}

        return await self._with_undo(
            scope, command="memory.reopen_contradiction",
            inverse={"contradiction_id": doc.id, "restore": ",".join(
                f"{item['assertion_id']}@{item['revision_id']}" for item in restore)},
            summary="处理一处说法对不上的地方", apply=apply)

    async def reopen(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """撤回一次裁决：恢复撤掉的断言；「都对」的取消指纹并重算这一组。"""
        assert isinstance(payload, ReopenInput)
        _owner_only(scope, ctx)
        svc, projection = self._service(), self._projection()
        doc = await projection.maps.contradiction(svc.ledger_store(), scope,
                                                  payload.contradiction_id)
        if doc is None:
            raise NotFoundError("没有这处矛盾")
        pairs = [p.split("@", 1) for p in payload.restore.split(",") if p]
        if any(assertion_id not in doc.assertion_ids for assertion_id, _ in pairs):
            # 只能恢复这处矛盾里的断言：反向命令不是还原任意断言的后门
            raise InvalidRequestError("要恢复的断言不在这处矛盾里")
        async with svc.storage().unit_of_work(scope) as uow:
            # 先把原来那处改回在开，再恢复断言：重算时更新它，不另开一个新 id
            await projection.maps.put_contradiction(uow, scope, replace(
                doc, state="open", kept_assertion_id=None, resolved_at=None,
                dismissed_values=None))
            for assertion_id, revision_id in pairs:
                await svc.ledger.restore_in(uow, scope, assertion_id, revision_id=revision_id,
                                            state="active")
            await projection.contradictions.recheck(uow, scope, doc.subject_id, doc.predicate)
        return CommandResult(ok=True, data={"contradiction_id": doc.id, "reopened": True})
