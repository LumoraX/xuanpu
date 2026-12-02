"""管家线的命令与查询：魂、名字、对外名义、跟进、关注，以及对话检索与档案。

命令全是主人自己地盘里的改动（``OWNER_DOMAIN``），都带表单（红线 8），除打发关注外都带撤回：
撤回的反向命令登记在 ``UndoRegistry``，经命令总线照样过闸、留痕。

- 魂的两条命令只认主人本人（``scope.actor.kind == "owner"``）；管家与外来内容改不了魂（R1 在
  闸门里拦外来内容，这里再拦非主人执行者）。
- 事件用处理函数收到的作用域写，不换执行者。
- ``steward.restore_followup`` 是跟进撤回用的反向命令（把下次时间与状态原样放回），
  也在「更多」里有表单，本身不再带撤回。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta  # noqa: TC003 —— pydantic 模型字段要运行时解析
from typing import TYPE_CHECKING, Annotated, Any, Literal, get_args

from pydantic import BaseModel, Field, StringConstraints

from server.contexts.steward import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.steward.adapters.documents import PendingEvent
from server.contexts.steward.domain.messages import message_json
from server.contexts.steward.domain.onboarding import next_question
from server.contexts.steward.domain.soul import OUTWARD_MODES, ButlerProfile, Soul
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.conversation import ConversationService
    from server.contexts.steward.application.soul_service import SoulService
    from server.contexts.steward.domain.followups import FollowUp
    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import UndoRegistry
    from server.kernel.scope import Scope

__all__ = ["command_specs", "query_specs"]

OutwardMode = Literal["owner_confirmed_as_owner;grant_as_butler", "always_as_owner",
                      "always_as_butler"]
FollowUpState = Literal["active", "snoozed", "cancelled", "done"]
if get_args(OutwardMode) != OUTWARD_MODES:  # 两处写法要一致：表单可选值来自这里
    raise RuntimeError("OutwardMode 与 domain.soul.OUTWARD_MODES 不一致")

_SOUL_ONLY_OWNER = "魂只有主人自己能改"


def _label(zh: str, en: str, **extra: Any) -> dict[str, Any]:
    """表单字段的中英文案，``extra`` 里可加 ``multiline``、``ref``。"""
    return {"label": {"zh": zh, "en": en}, **extra}


class UpdateSoulInput(BaseModel):
    """改魂的入参。"""

    text: str = Field(min_length=1, max_length=20000,
                      json_schema_extra=_label("魂", "Soul", multiline=True))


class NoInput(BaseModel):
    """不带入参的命令或查询。"""


class SetNameInput(BaseModel):
    """给管家起名字；空串只给撤回用（清掉名字）。"""

    name: Annotated[str, StringConstraints(strip_whitespace=True, max_length=20)] = Field(
        json_schema_extra=_label("名字（1–20 字）", "Name (1-20 characters)"))


class SetOutwardInput(BaseModel):
    """对外名义。"""

    mode: OutwardMode = Field(json_schema_extra=_label("对外名义", "Outward name"))


class SnoozeInput(BaseModel):
    """把一条跟进推后几天。"""

    followup_id: str = Field(json_schema_extra=_label("跟进", "Follow-up", ref="steward.followup"))
    days: int = Field(ge=1, le=30, json_schema_extra=_label("推后几天", "Days to snooze"))


class FollowUpInput(BaseModel):
    """只指一条跟进。"""

    followup_id: str = Field(json_schema_extra=_label("跟进", "Follow-up", ref="steward.followup"))


class RestoreFollowUpInput(BaseModel):
    """把一条跟进的下次时间与状态原样放回（撤回用）。"""

    followup_id: str = Field(json_schema_extra=_label("跟进", "Follow-up", ref="steward.followup"))
    next_at: datetime = Field(json_schema_extra=_label("下次提醒", "Next nudge"))
    state: FollowUpState = Field(json_schema_extra=_label("状态", "State"))


class DismissConcernInput(BaseModel):
    """不再提某条关注。"""

    concern_id: str = Field(json_schema_extra=_label("关注", "Concern", ref="steward.concern"))


class SearchParams(BaseModel):
    """检索对话的参数。"""

    q: str = Field(min_length=1, max_length=200)
    limit: int = Field(20, ge=1, le=20)


class FollowUpsParams(BaseModel):
    """列跟进的参数。"""

    state: FollowUpState | None = None


class ConcernsParams(BaseModel):
    """列关注的参数。"""

    include_dismissed: bool = False


def _followup_json(f: FollowUp) -> dict[str, Any]:
    """跟进的 JSON：时间写成 ISO 串。"""
    return {"id": f.id, "kind": f.kind, "ref": f.ref, "reason": f.reason,
            "next_at": f.next_at.isoformat(),
            "nudged_at": None if f.nudged_at is None else f.nudged_at.isoformat(),
            "state": f.state}


def _fail(reason: str) -> CommandResult:
    """办不成：理由写给主人看。"""
    return CommandResult(ok=False, data={}, reason=reason)


class _Handlers:
    """命令的处理函数；依赖都延迟取（组合时还没装好）。"""

    def __init__(self, souls: Callable[[], SoulService], docs: Callable[[], StewardDocuments],
                 undo: Callable[[], UndoRegistry], clock: Callable[[], datetime]) -> None:
        """记下依赖。"""
        self._souls, self._docs, self._undo, self._clock = souls, docs, undo, clock

    async def _done(self, scope: Scope, command: str, inverse: dict[str, Any], summary: str,
                    data: dict[str, Any] | None = None) -> CommandResult:
        """办成之后登记撤回，交回带句柄的结果。"""
        handle = await self._undo().register(scope, command=command, inverse=inverse,
                                             summary=summary)
        return CommandResult(ok=True, data=data or {}, undo=handle)

    # ---- 魂 ----

    async def update_soul(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """改魂：只认主人本人；撤回回到改前（默认魂则重置）。"""
        assert isinstance(m, UpdateSoulInput)
        if scope.actor.kind != "owner":
            return _fail(_SOUL_ONLY_OWNER)
        docs = self._docs()
        old = await docs.get_soul(scope)
        version = 1 if old is None else old.version + 1
        await docs.put_soul(
            scope, Soul(m.text, 0, "owner"), expected_version=None if old is None else old.version,
            events=[PendingEvent("steward.SoulChanged", {"version": version})])
        command, inverse = ("steward.reset_soul", {}) if old is None \
            else ("steward.update_soul", {"text": old.text})
        return await self._done(scope, command, inverse, "改了魂", {"version": version})

    async def reset_soul(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """魂回到默认；本来就是默认时什么都不动，仍交回一个空转的撤回句柄。"""
        if scope.actor.kind != "owner":
            return _fail(_SOUL_ONLY_OWNER)
        docs = self._docs()
        old = await docs.get_soul(scope)
        if old is None:
            return await self._done(scope, "steward.reset_soul", {}, "魂本来就是默认的",
                                    {"unchanged": True})
        await docs.delete_soul(scope, expected_version=old.version,
                               events=[PendingEvent("steward.SoulChanged", {"version": 0})])
        return await self._done(scope, "steward.update_soul", {"text": old.text},
                                "魂回到默认", {"unchanged": False})

    # ---- 名字与对外名义 ----

    async def _write_profile(self, scope: Scope, old: ButlerProfile,
                             new: ButlerProfile) -> None:
        """按版本写档案并发 ``ProfileChanged``。"""
        await self._docs().put_profile(
            scope, new, expected_version=None if old.version == 0 else old.version,
            events=[PendingEvent("steward.ProfileChanged", {"version": old.version + 1})])

    async def set_butler_name(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """起名字；空串清掉名字（撤回「本来没有名字」时用）。"""
        assert isinstance(m, SetNameInput)
        old = await self._souls().profile(scope)
        await self._write_profile(scope, old, replace(old, name=m.name or None))
        return await self._done(scope, "steward.set_butler_name", {"name": old.name or ""},
                                "改了管家的名字", {"name": m.name or None})

    async def set_outward_name(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """改对外名义。"""
        assert isinstance(m, SetOutwardInput)
        old = await self._souls().profile(scope)
        await self._write_profile(scope, old, replace(old, outward_mode=m.mode))
        return await self._done(scope, "steward.set_outward_name", {"mode": old.outward_mode},
                                "改了对外名义", {"mode": m.mode})

    # ---- 跟进 ----

    async def _live_followup(self, scope: Scope, followup_id: str) -> FollowUp | CommandResult:
        """取一条还能动的跟进；没有或已取消、办完就给出办不成的结果。"""
        f = await self._docs().get_followup(scope, followup_id)
        if f is None:
            return _fail("没有这条跟进")
        if f.state in ("cancelled", "done"):
            return _fail("这条跟进已经结束，不能再改")
        return f

    async def _change_followup(self, scope: Scope, old: FollowUp, new: FollowUp,
                               summary: str) -> CommandResult:
        """写新的跟进（标签随旧的，``replace`` 带着），撤回时把旧的下次时间与状态放回。"""
        await self._docs().put_followup(scope, new)
        inverse = {"followup_id": old.id, "next_at": old.next_at.isoformat(),
                   "state": old.state}
        return await self._done(scope, "steward.restore_followup", inverse, summary,
                                {"id": new.id, "state": new.state,
                                 "next_at": new.next_at.isoformat()})

    async def snooze_followup(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """把跟进推后 ``days`` 天，状态记为 ``snoozed``。"""
        assert isinstance(m, SnoozeInput)
        f = await self._live_followup(scope, m.followup_id)
        if isinstance(f, CommandResult):
            return f
        new = replace(f, next_at=self._clock() + timedelta(days=m.days), state="snoozed")
        return await self._change_followup(scope, f, new, f"把跟进推后 {m.days} 天")

    async def cancel_followup(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """取消一条跟进。"""
        assert isinstance(m, FollowUpInput)
        f = await self._live_followup(scope, m.followup_id)
        if isinstance(f, CommandResult):
            return f
        return await self._change_followup(scope, f, replace(f, state="cancelled"),
                                           "取消了一条跟进")

    async def restore_followup(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """把跟进的下次时间与状态原样放回（撤回用）。"""
        assert isinstance(m, RestoreFollowUpInput)
        f = await self._docs().get_followup(scope, m.followup_id)
        if f is None:
            return _fail("没有这条跟进")
        await self._docs().put_followup(scope, replace(f, next_at=m.next_at, state=m.state))
        return CommandResult(ok=True, data={"id": f.id, "state": m.state})

    # ---- 关注 ----

    async def dismiss_concern(self, scope: Scope, m: Any, ctx: CommandContext) -> CommandResult:
        """不再提这条关注；不可撤回，已打发过的原样成功。"""
        assert isinstance(m, DismissConcernInput)
        docs = self._docs()
        c = await docs.get_concern(scope, m.concern_id)
        if c is None:
            return _fail("没有这条关注")
        if not c.dismissed:
            await docs.put_concern(
                scope, replace(c, dismissed=True),
                events=[PendingEvent("steward.ConcernDismissed",
                                     {"concern_id": c.id, "kind": c.kind})])
        return CommandResult(ok=True, data={"id": c.id})


def command_specs(*, souls: Callable[[], SoulService], docs: Callable[[], StewardDocuments],
                  undo: Callable[[], UndoRegistry],
                  clock: Callable[[], datetime]) -> list[CommandSpec]:
    """管家线的八条命令（七条主命令加跟进的反向命令）。

    ``clock`` 给推后跟进算新的下次时间。
    """
    h = _Handlers(souls, docs, undo, clock)

    def spec(name: str, model: type[BaseModel], handler: Any, zh: str, en: str, section: str,
             *, list_query: str, touches: frozenset[Any] = frozenset(),
             undoable: bool = True) -> CommandSpec:
        """一条命令的声明：主人自己的地盘，修改，带表单与这一栏的列表查询。"""
        form = replace(form_from_model(model, section=section), list_query=list_query)
        return CommandSpec(name=name, input_model=model, handler=handler, form=form,
                           effect=EffectClass.OWNER_DOMAIN, change="modify",
                           title={"zh": zh, "en": en}, touches=touches, undoable=undoable)

    soul, setting = frozenset({"soul"}), frozenset({"setting"})
    return [
        spec("steward.update_soul", UpdateSoulInput, h.update_soul, "改魂", "Edit soul",
             "settings", list_query="steward.profile", touches=soul),
        spec("steward.reset_soul", NoInput, h.reset_soul, "魂回到默认", "Reset soul",
             "settings", list_query="steward.profile", touches=soul),
        spec("steward.set_butler_name", SetNameInput, h.set_butler_name, "给管家起名字",
             "Name the butler", "settings", list_query="steward.profile", touches=setting),
        spec("steward.set_outward_name", SetOutwardInput, h.set_outward_name, "改对外名义",
             "Set outward name", "settings", list_query="steward.profile", touches=setting),
        spec("steward.snooze_followup", SnoozeInput, h.snooze_followup, "推后一条跟进",
             "Snooze follow-up", "reminders", list_query="steward.followups"),
        spec("steward.cancel_followup", FollowUpInput, h.cancel_followup, "取消一条跟进",
             "Cancel follow-up", "reminders", list_query="steward.followups"),
        spec("steward.restore_followup", RestoreFollowUpInput, h.restore_followup,
             "恢复一条跟进", "Restore follow-up", "reminders",
             list_query="steward.followups", undoable=False),
        spec("steward.dismiss_concern", DismissConcernInput, h.dismiss_concern, "不再提这件事",
             "Dismiss concern", "matters", list_query="steward.concerns", undoable=False),
    ]


def query_specs(*, docs: Callable[[], StewardDocuments],
                conversation: Callable[[], ConversationService],
                souls: Callable[[], SoulService]) -> list[QuerySpec]:
    """管家线的五条查询：对话检索、跟进、关注、档案、魂。"""

    async def search(scope: Scope, p: BaseModel) -> dict[str, Any]:
        """全文检索以前的对话。"""
        assert isinstance(p, SearchParams)
        found = await conversation().search(scope, p.q)
        return {"items": [message_json(m) for m in found[:p.limit]]}

    async def followups(scope: Scope, p: BaseModel) -> dict[str, Any]:
        """列跟进，可按状态过滤。"""
        assert isinstance(p, FollowUpsParams)
        items = await docs().followups(scope, state=p.state)
        return {"items": [_followup_json(f) for f in items]}

    async def concerns(scope: Scope, p: BaseModel) -> dict[str, Any]:
        """列关注，缺省不含已打发的。"""
        assert isinstance(p, ConcernsParams)
        items = await docs().concerns(scope, include_dismissed=p.include_dismissed)
        return {"items": [
            {"id": c.id, "kind": c.kind, "ref": c.ref, "evidence_ref": c.evidence_ref,
             "summary": c.summary, "score": c.score, "surfaced": c.surfaced,
             "dismissed": c.dismissed,
             "last_surfaced_at": None if c.last_surfaced_at is None
             else c.last_surfaced_at.isoformat()} for c in items]}

    async def profile(scope: Scope, p: BaseModel) -> dict[str, Any]:
        """管家档案：名字、对外名义、是否问过对外名义、头几天是否在进行。"""
        pr = await docs().get_profile(scope) or ButlerProfile.initial()
        running = pr.onboarding_started_at is not None and next_question(
            pr.onboarding_asked, outward_asked=pr.outward_asked_at is not None) is not None
        return {"name": pr.name, "outward_mode": pr.outward_mode,
                "outward_asked": pr.outward_asked_at is not None, "onboarding": running}

    async def soul(scope: Scope, p: BaseModel) -> dict[str, Any]:
        """当前的魂：文字、版本（默认魂为 0）、是否还是默认。"""
        current = await souls().soul(scope)
        return {"text": current.text, "version": current.version,
                "is_default": current.edited_by == "default"}

    return [
        QuerySpec("steward.conversation_search", SearchParams, search),
        QuerySpec("steward.followups", FollowUpsParams, followups),
        QuerySpec("steward.concerns", ConcernsParams, concerns),
        QuerySpec("steward.profile", NoInput, profile),
        QuerySpec("steward.soul", NoInput, soul),
    ]
