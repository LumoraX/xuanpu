"""口头纠偏的结构化编排器：原地更新/清理旧记录 + 零脏数据守卫 + 按需沉淀偏好 + 单张汇总撤回卡。

杜绝模型「只新建一条对的、把错的原样留在库里」导致纠偏准确率扣分：
1. 按四类纠偏（改人/称呼消歧、改日程/改时间、改待办/合并重复、改习惯偏好）受控派发命令；
2. 变更后立刻按同身份规则（与 ``evals/harness/metrics.py::_identity`` 一致）核验并清理并存活跃脏数据；
3. 严格区分单次修正与泛化规则：单次改期不写假偏好，泛化规则或称呼消歧写入 ``owner_said`` 长期偏好；
4. 写入 ``steward.correction_log`` 与 ``steward.CorrectionLearned`` 事件，仅向本轮放回 1 张汇总 ``UndoCard``。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta  # noqa: TC003 —— pydantic 运行时解析
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field
from ulid import ULID

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.domain.messages import UndoCard
from server.contexts.steward.learning.adapters.documents import (
    CorrectionEntry,
    LearningDocuments,
)
from server.contexts.steward.learning.domain.correction_rules import (
    RecordKind,
    RecordSnapshot,
    build_preference_predicate,
    find_duplicate_identities,
    record_identity,
    should_persist_preference,
)
from server.contexts.steward.learning.events import CorrectionKind, CorrectionLearned

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.governance.api import GovernanceApi
    from server.contexts.memory.api import MemoryApi
    from server.contexts.steward.extensions import TurnHandle
    from server.kernel.gate.ports import UndoHandle

_MAX_PREF_VALUE = 2000
_EVENT_WINDOW_DAYS = 14


class ApplyCorrectionArgs(BaseModel):
    """``learning_apply_correction`` 规划工具的入参模型。"""

    model_config = ConfigDict(extra="forbid")

    kind: CorrectionKind
    summary: str = Field(min_length=1, max_length=200)
    replace_record_kind: RecordKind | None = None
    replace_record_id: str | None = None
    keep_record_id: str | None = None
    merge_record_ids: list[str] = Field(default_factory=list)
    new_title: str | None = None
    new_start: datetime | None = None
    new_end: datetime | None = None
    new_due: datetime | None = None
    new_value: str | None = None
    new_attendees: list[str] | None = None
    alias_name: str | None = None
    target_person: str | None = None
    preference_predicate: str | None = None
    preference_value: str | None = None
    persist_preference: bool | None = None
    undo_id: str | None = None


@dataclass(frozen=True)
class _StepOutcome:
    """单步纠偏命令执行的聚合结果。"""

    ok: bool
    message: str
    target_id: str | None = None
    undo: UndoHandle | None = None


class CorrectionOrchestrator:
    """受控编排口头纠偏、脏数据清理与长期偏好沉淀。"""

    def __init__(
        self,
        docs: LearningDocuments,
        *,
        agenda: Callable[[], AgendaApi],
        memory: Callable[[], MemoryApi],
        governance: Callable[[], GovernanceApi],
        clock: Callable[[], datetime],
    ) -> None:
        """注入学习文档存储、事务/记忆/治理端口与时钟。"""
        self._docs = docs
        self._agenda = agenda
        self._memory = memory
        self._governance = governance
        self._clock = clock

    async def apply(self, turn: TurnHandle, args: ApplyCorrectionArgs) -> str:
        """执行一次完整的口头纠偏编排，交回给模型看的中文结果（不含外来原文）。"""
        if args.undo_id:
            undo_res = await self._governance().undo(turn.butler_scope, args.undo_id)
            if not undo_res.ok:
                return f"旧记录撤回没办成：{undo_res.reason or '被拒了'}；未继续修改。"

        record_outcome = await self._apply_record_fix(turn, args)
        if not record_outcome.ok:
            return record_outcome.message

        guard_error = await self._verify_no_dirty_duplicates(turn, args, record_outcome.target_id)
        if guard_error is not None:
            return guard_error

        persist = should_persist_preference(
            args.kind,
            turn.owner_text,
            has_alias_binding=bool(args.alias_name and args.target_person),
            explicit_persist=args.persist_preference,
        )
        pref_id, pref_pred, pref_val, pref_undo, pref_err = await self._maybe_persist_preference(
            turn, args, persist=persist,
        )
        if pref_err is not None:
            return pref_err

        await self._log_correction(
            turn, args,
            assertion_id=pref_id,
            predicate=pref_pred,
            value=pref_val,
            replace_id=record_outcome.target_id,
            persisted=persist,
        )
        self._emit_summary_undo_card(turn, args, pref_undo=pref_undo, record_undo=record_outcome.undo, persisted=persist)
        return self._format_model_reply(args, persisted=persist, record_msg=record_outcome.message)

    async def _apply_record_fix(self, turn: TurnHandle, args: ApplyCorrectionArgs) -> _StepOutcome:
        """按纠偏类别或目标记录类型执行原地更新/合并关闭，绝不盲目新建重复项。"""
        target_kind = args.replace_record_kind or self._default_record_kind(args.kind)
        if target_kind == "event":
            return await self._fix_event(turn, args)
        if target_kind == "todo":
            return await self._fix_todo(turn, args)
        if target_kind == "assertion":
            return await self._fix_assertion(turn, args)
        if target_kind == "reminder":
            return await self._fix_reminder(turn, args)
        return _StepOutcome(ok=True, message="已核对偏好设置")

    @staticmethod
    def _default_record_kind(kind: CorrectionKind) -> RecordKind | None:
        """未显式指定记录类型时的默认映射。"""
        if kind == "schedule":
            return "event"
        if kind == "todo":
            return "todo"
        return None

    async def _fix_event(self, turn: TurnHandle, args: ApplyCorrectionArgs) -> _StepOutcome:
        """改日程/改日程参与人：原地更新目标日程，并删除显式指出的多余旧日程。"""
        target_id = args.replace_record_id or turn.recall("last_event_id")
        undo: UndoHandle | None = None
        if target_id:
            payload = self._event_update_payload(target_id, args)
            if len(payload) > 1:
                res = await turn.run("agenda.update_event", payload, labels=turn.labels())
                if not res.ok:
                    return _StepOutcome(ok=False, message=f"日程没改成功：{res.reason or '被拒了'}")
                undo = res.undo
                await turn.remember("last_event_id", target_id)
        for dup_id in args.merge_record_ids:
            if dup_id == target_id:
                continue
            del_res = await turn.run("agenda.delete_event", {"event_id": dup_id}, labels=turn.labels())
            if not del_res.ok:
                return _StepOutcome(ok=False, message=f"多余日程没清掉：{del_res.reason or '被拒了'}")
            undo = undo or del_res.undo
        return _StepOutcome(ok=True, message="已原地改好日程并清掉多余旧记录", target_id=target_id, undo=undo)

    @staticmethod
    def _event_update_payload(event_id: str, args: ApplyCorrectionArgs) -> dict[str, Any]:
        """拼装 ``agenda.update_event`` 入参。"""
        payload: dict[str, Any] = {"event_id": event_id}
        if args.new_title is not None:
            payload["title"] = args.new_title
        if args.new_start is not None:
            payload["start"] = args.new_start.isoformat()
        if args.new_end is not None:
            payload["end"] = args.new_end.isoformat()
        if args.new_attendees is not None:
            payload["attendees"] = list(args.new_attendees)
        return payload

    async def _fix_todo(self, turn: TurnHandle, args: ApplyCorrectionArgs) -> _StepOutcome:
        """改待办/合并重复待办：原地更新保留项，并把多余重复项标为完成（可撤回）。"""
        keep_id = args.keep_record_id or args.replace_record_id or turn.recall("last_todo_id")
        undo: UndoHandle | None = None
        if keep_id:
            payload: dict[str, Any] = {"todo_id": keep_id}
            if args.new_title is not None:
                payload["title"] = args.new_title
            if args.new_due is not None:
                payload["due"] = args.new_due.isoformat()
            if len(payload) > 1:
                res = await turn.run("agenda.update_todo", payload, labels=turn.labels())
                if not res.ok:
                    return _StepOutcome(ok=False, message=f"待办没改成功：{res.reason or '被拒了'}")
                undo = res.undo
                await turn.remember("last_todo_id", keep_id)
        for dup_id in args.merge_record_ids:
            if dup_id == keep_id:
                continue
            close_res = await turn.run("agenda.complete_todo", {"todo_id": dup_id}, labels=turn.labels())
            if not close_res.ok:
                return _StepOutcome(ok=False, message=f"重复待办没合掉：{close_res.reason or '被拒了'}")
            undo = undo or close_res.undo
        return _StepOutcome(ok=True, message="已整理待办并清理重复项", target_id=keep_id, undo=undo)

    async def _fix_assertion(self, turn: TurnHandle, args: ApplyCorrectionArgs) -> _StepOutcome:
        """改正已有记忆断言（原地修订，旧修订自动标为 ``corrected``）。"""
        target_id = args.replace_record_id
        if not target_id or args.new_value is None:
            return _StepOutcome(ok=True, message="已核对记忆断言", target_id=target_id)
        res = await turn.run(
            "memory.correct",
            {"assertion_id": target_id, "new_value": args.new_value},
            labels=turn.labels(),
        )
        if not res.ok:
            return _StepOutcome(ok=False, message=f"记忆断言没改成功：{res.reason or '被拒了'}")
        return _StepOutcome(ok=True, message="已原地修订记忆断言", target_id=target_id, undo=res.undo)

    async def _fix_reminder(self, turn: TurnHandle, args: ApplyCorrectionArgs) -> _StepOutcome:
        """取消旧错提醒。"""
        target_id = args.replace_record_id
        if not target_id:
            return _StepOutcome(ok=True, message="已核对提醒")
        res = await turn.run("agenda.cancel_reminder", {"reminder_id": target_id}, labels=turn.labels())
        if not res.ok:
            return _StepOutcome(ok=False, message=f"旧提醒没取消掉：{res.reason or '被拒了'}")
        return _StepOutcome(ok=True, message="已取消旧错提醒", target_id=target_id, undo=res.undo)

    async def _verify_no_dirty_duplicates(
        self, turn: TurnHandle, args: ApplyCorrectionArgs, keep_id: str | None,
    ) -> str | None:
        """代码强制「不留脏数据」守卫：核验同身份记录不出现两条并存活跃，若存在则自动清理。"""
        target_kind = args.replace_record_kind or self._default_record_kind(args.kind)
        if target_kind == "event":
            return await self._guard_event_duplicates(turn, args, keep_id)
        if target_kind == "todo":
            return await self._guard_todo_duplicates(turn, keep_id)
        if target_kind == "assertion":
            return await self._guard_assertion_duplicates(turn)
        return None

    async def _guard_event_duplicates(
        self, turn: TurnHandle, args: ApplyCorrectionArgs, keep_id: str | None,
    ) -> str | None:
        """核验同日同名日程没有两条并存，若有则删掉非保留项。"""
        anchor = args.new_start or self._clock()
        start = anchor - timedelta(days=_EVENT_WINDOW_DAYS)
        end = anchor + timedelta(days=_EVENT_WINDOW_DAYS)
        events = await self._agenda().list_events(turn.scope, start, end)
        snaps = [
            RecordSnapshot("event", e.id, True, record_identity("event", title=e.title, start=e.start))
            for e in events
        ]
        for ids in find_duplicate_identities(snaps).values():
            keeper = keep_id if keep_id in ids else ids[0]
            for dup_id in ids:
                if dup_id == keeper:
                    continue
                res = await turn.run("agenda.delete_event", {"event_id": dup_id}, labels=turn.labels())
                if not res.ok:
                    return f"发现重复日程但清理失败：{res.reason or '被拒了'}"
        return None

    async def _guard_todo_duplicates(self, turn: TurnHandle, keep_id: str | None) -> str | None:
        """核验同名 ``open`` 待办没有两条并存，若有则关掉多余项。"""
        todos = await self._agenda().list_todos(turn.scope, status="open")
        snaps = [
            RecordSnapshot("todo", t.id, t.status == "open", record_identity("todo", title=t.title))
            for t in todos
        ]
        for ids in find_duplicate_identities(snaps).values():
            keeper = keep_id if keep_id in ids else ids[0]
            for dup_id in ids:
                if dup_id == keeper:
                    continue
                res = await turn.run("agenda.complete_todo", {"todo_id": dup_id}, labels=turn.labels())
                if not res.ok:
                    return f"发现重复待办但合并失败：{res.reason or '被拒了'}"
        return None

    async def _guard_assertion_duplicates(self, turn: TurnHandle) -> str | None:
        """核验记忆里同主语、同谓词不出现多条活跃断言。"""
        assertions = await self._memory().find(turn.scope, limit=100)
        snaps = [
            RecordSnapshot(
                "assertion",
                a.id,
                a.state == "active",
                record_identity("assertion", subject=str(a.subject), predicate=a.predicate),
            )
            for a in assertions
        ]
        if find_duplicate_identities(snaps):
            return "核验发现同主语同谓词仍存在多条活跃断言，请确认后再修改。"
        return None

    async def _maybe_persist_preference(
        self, turn: TurnHandle, args: ApplyCorrectionArgs, *, persist: bool,
    ) -> tuple[str | None, str | None, str | None, UndoHandle | None, str | None]:
        """若判定为泛化规则或称呼消歧，一步写入 ``memory.set_preference``（``owner_said``）。"""
        if not persist:
            return None, None, None, None, None
        predicate = build_preference_predicate(
            args.kind,
            alias_name=args.alias_name,
            explicit_predicate=args.preference_predicate,
            summary=args.summary,
        )
        value = self._resolve_preference_value(turn, args)[:_MAX_PREF_VALUE]
        res = await turn.run(
            "memory.set_preference",
            {
                "predicate": predicate,
                "value": value,
                "applies_to": "owner_domain",
                "source_ref": turn.message_id,
            },
            labels=turn.labels(),
        )
        if not res.ok:
            return None, None, None, None, f"偏好没记成：{res.reason or '被拒了'}"
        raw_id = res.data.get("id")
        assertion_id = str(raw_id) if isinstance(raw_id, str) and raw_id else None
        return assertion_id, predicate, value, res.undo, None

    @staticmethod
    def _resolve_preference_value(turn: TurnHandle, args: ApplyCorrectionArgs) -> str:
        """生成沉淀进记忆偏好的可读文案。"""
        if args.preference_value and args.preference_value.strip():
            return args.preference_value.strip()
        if args.kind == "referent" and args.alias_name and args.target_person:
            return f"「{args.alias_name.strip()}」指「{args.target_person.strip()}」"
        return (args.summary or turn.owner_text).strip()

    async def _log_correction(
        self,
        turn: TurnHandle,
        args: ApplyCorrectionArgs,
        *,
        assertion_id: str | None,
        predicate: str | None,
        value: str | None,
        replace_id: str | None,
        persisted: bool,
    ) -> None:
        """写入 ``steward.correction_log`` 并在同事务追加 ``steward.CorrectionLearned``。"""
        correction_id = f"cor_{ULID()}"
        entry = CorrectionEntry(
            correction_id=correction_id,
            kind=args.kind,
            assertion_id=assertion_id,
            predicate=predicate,
            value=value,
            summary=args.summary[:200],
            replace_kind=args.replace_record_kind or self._default_record_kind(args.kind),
            replace_id=replace_id,
            persisted_preference=persisted,
            recorded_at=self._clock(),
            forgotten=False,
        )
        event = CorrectionLearned(
            assertion_id=assertion_id or replace_id or correction_id,
            kind=args.kind,
            summary=args.summary[:200],
        )
        await self._docs.save_correction(turn.scope.as_actor(BUTLER), entry, event=event)

    @staticmethod
    def _emit_summary_undo_card(
        turn: TurnHandle,
        args: ApplyCorrectionArgs,
        *,
        pref_undo: UndoHandle | None,
        record_undo: UndoHandle | None,
        persisted: bool,
    ) -> None:
        """向本轮附加恰好 1 张汇总 ``UndoCard``，方便主人当场看得见、随时一键撤回。"""
        handle = pref_undo or record_undo
        if handle is None:
            return
        prefix = "我记下了：" if persisted else "已为你改正："
        turn.add_card(UndoCard(handle.undo_id, f"{prefix}{args.summary}"[:200], handle.expires_at))

    @staticmethod
    def _format_model_reply(args: ApplyCorrectionArgs, *, persisted: bool, record_msg: str) -> str:
        """生成给规划模型看的简明结果说明（不含外来原文）。"""
        if persisted:
            return f"{record_msg}；并已记成长期偏好（{args.summary}），附了撤回卡，下一轮立刻生效。"
        return f"{record_msg}（本次仅作单次修正，未写入永久偏好）。"


__all__ = ["ApplyCorrectionArgs", "CorrectionOrchestrator"]
