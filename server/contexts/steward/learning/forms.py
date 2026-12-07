"""纠偏学习（E2）的领域命令、声明式表单与查询。

- 命令 ``learning.forget_correction``：「更多 · 人与关系」（``people`` 栏），``OWNER_DOMAIN``，
  撤回一条由纠偏学到的习惯或称呼断言，30 天内可经反向命令 ``learning.restore_correction`` 撤回；
- 查询 ``learning.insights``：返回学到的活跃纠偏断言列表与不含内容的本机匿名计数。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.memory.api import AssertionDraft
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.memory.api import MemoryApi
    from server.contexts.steward.learning.adapters.documents import (
        CorrectionEntry,
        LearningDocuments,
    )
    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

SECTION = "people"
"""表单在「更多」里归属的栏目（人与关系）。"""
_FORBID = ConfigDict(extra="forbid")


def _label(zh: str, en: str, **extra: Any) -> dict[str, Any]:
    """表单字段的中英文案。"""
    return {"label": {"zh": zh, "en": en}, **extra}


class ForgetCorrectionInput(BaseModel):
    """``learning.forget_correction`` 入参：撤回一条纠偏学到的偏好断言。"""

    model_config = _FORBID

    correction_id: str = Field(
        min_length=1,
        json_schema_extra=_label("纠偏记录", "Learned correction", ref="steward.correction_log"),
    )


class RestoreCorrectionInput(BaseModel):
    """``learning.restore_correction`` 入参（撤回遗忘用的反向命令）。"""

    model_config = _FORBID

    correction_id: str = Field(
        min_length=1,
        json_schema_extra=_label("纠偏记录", "Learned correction", ref="steward.correction_log"),
    )
    predicate: str | None = Field(
        default=None,
        json_schema_extra=_label("偏好谓词", "Preference predicate"),
    )
    value: str | None = Field(
        default=None,
        json_schema_extra=_label("偏好内容", "Preference value"),
    )


class InsightsParams(BaseModel):
    """``learning.insights`` 查询入参。"""

    model_config = _FORBID

    include_single_fixes: bool = False


def _entry_json(entry: CorrectionEntry) -> dict[str, Any]:
    """纠偏日志条目转为对外 JSON。"""
    return {
        "correction_id": entry.correction_id,
        "assertion_id": entry.assertion_id,
        "kind": entry.kind,
        "predicate": entry.predicate,
        "value": entry.value,
        "summary": entry.summary,
        "persisted_preference": entry.persisted_preference,
        "recorded_at": entry.recorded_at.isoformat(),
    }


class LearningHandlers:
    """纠偏学习命令与查询处理器。"""

    def __init__(
        self,
        docs: LearningDocuments,
        *,
        memory: Callable[[], MemoryApi],
        undo: Callable[[], UndoRegistry],
    ) -> None:
        """注入学习文档存储、记忆接口与撤回登记处。"""
        self._docs = docs
        self._memory = memory
        self._undo = undo

    async def forget_correction(
        self, scope: Scope, payload: BaseModel, ctx: CommandContext,
    ) -> CommandResult:
        """忘掉一条由纠偏学到的习惯或称呼断言，并登记 30 天可撤回句柄。"""
        assert isinstance(payload, ForgetCorrectionInput)
        entry = await self._docs.get_correction(scope, payload.correction_id)
        if entry is None:
            raise NotFoundError(f"没有这条纠偏记录：{payload.correction_id}")
        if entry.forgotten:
            raise ConflictError("这条纠偏记录已经被忘掉了")

        if entry.assertion_id is not None:
            # 若记忆里该断言仍在则一并删除，避免继续影响下一轮规划
            active_ids = {a.id for a in await self._memory().preferences(scope) if a.state == "active"}
            if entry.assertion_id in active_ids:
                await self._memory().forget(scope, entry.assertion_id)

        updated = replace(entry, forgotten=True)
        await self._docs.save_correction(scope, updated)
        handle = await self._undo().register(
            scope,
            command="learning.restore_correction",
            inverse={
                "correction_id": entry.correction_id,
                "predicate": entry.predicate,
                "value": entry.value,
            },
            summary=f"忘掉纠偏：{entry.summary}"[:120],
        )
        return CommandResult(
            ok=True,
            data={"correction_id": entry.correction_id, "forgotten": True},
            undo=handle,
        )

    async def restore_correction(
        self, scope: Scope, payload: BaseModel, ctx: CommandContext,
    ) -> CommandResult:
        """撤回「忘掉纠偏」：恢复纠偏日志并按需写回 ``owner_said`` 偏好断言。"""
        assert isinstance(payload, RestoreCorrectionInput)
        entry = await self._docs.get_correction(scope, payload.correction_id)
        if entry is None:
            raise NotFoundError(f"没有这条纠偏记录：{payload.correction_id}")

        new_assertion_id = entry.assertion_id
        pred = payload.predicate or entry.predicate
        val = payload.value or entry.value
        if entry.persisted_preference and pred and val:
            recorded = await self._memory().record(
                scope,
                AssertionDraft(
                    subject="self",
                    predicate=pred,
                    value=val,
                    provenance="owner_said",
                    source_kind="form",
                    source_ref=entry.correction_id,
                    label=OWNER_LABEL,
                    applies_to=EffectClass.OWNER_DOMAIN,
                ),
            )
            new_assertion_id = recorded.id

        restored = replace(entry, forgotten=False, assertion_id=new_assertion_id)
        await self._docs.save_correction(scope, restored)
        return CommandResult(
            ok=True,
            data={
                "correction_id": restored.correction_id,
                "assertion_id": restored.assertion_id,
                "forgotten": False,
            },
        )

    async def insights(self, scope: Scope, params: BaseModel) -> dict[str, Any]:
        """查询学到的纠偏列表与不含内容的本机匿名计数。"""
        assert isinstance(params, InsightsParams)
        entries = await self._docs.list_corrections(scope, include_forgotten=False)
        active_pref_ids = {
            a.id for a in await self._memory().preferences(scope) if a.state == "active"
        }
        visible: list[dict[str, Any]] = []
        for entry in entries:
            if not entry.persisted_preference and not params.include_single_fixes:
                continue
            if entry.assertion_id is not None and entry.assertion_id not in active_pref_ids:
                # 若主人已在「我 · 记忆」里手动忘掉该断言，不再展示为生效学习项
                continue
            visible.append(_entry_json(entry))
        counts = await self._docs.get_counts(scope)
        return {
            "learned_corrections": visible,
            "counts": counts.to_body(),
        }


def command_specs(handlers: LearningHandlers) -> tuple[CommandSpec, ...]:
    """返回 E2 的全部领域命令规范。"""
    forget_form = replace(
        form_from_model(ForgetCorrectionInput, section=SECTION),
        list_query="learning.insights",
    )
    restore_form = form_from_model(RestoreCorrectionInput, section=SECTION)
    return (
        CommandSpec(
            name="learning.forget_correction",
            input_model=ForgetCorrectionInput,
            handler=handlers.forget_correction,
            form=forget_form,
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "忘掉学到的纠偏", "en": "Forget learned correction"},
            change="delete",
            undoable=True,
        ),
        CommandSpec(
            name="learning.restore_correction",
            input_model=RestoreCorrectionInput,
            handler=handlers.restore_correction,
            form=restore_form,
            effect=EffectClass.OWNER_DOMAIN,
            title={"zh": "恢复已忘掉的纠偏", "en": "Restore forgotten correction"},
            change="create",
            undoable=False,
        ),
    )


def query_specs(handlers: LearningHandlers) -> tuple[QuerySpec, ...]:
    """返回 E2 的全部领域查询规范。"""
    return (
        QuerySpec(
            name="learning.insights",
            params_model=InsightsParams,
            handler=handlers.insights,
        ),
    )


__all__ = [
    "SECTION",
    "ForgetCorrectionInput",
    "InsightsParams",
    "LearningHandlers",
    "RestoreCorrectionInput",
    "command_specs",
    "query_specs",
]
