"""管家扩展 ``inquiry``（设计稿第 5.9 节）：要不要到外面查由代码判，查到的一律待核实。

- ``on_intent``：调 ``judge_gap``，结论记进本轮进度并写（或删）本轮的出网许可；判成不查或随口一提时
  ``limit_outside()``（L8 的 ``web_search`` 也不给）；不急的当场记成线索（只发 ``InquiryShelved``，不出声）；没接搜索的明说「这件事我没法到外面查」；
- ``planner_tools``：只按本轮判定给 ``inquiry_check``（一面）与 ``inquiry_research``（要调研，本轮有委托
  才给）；染了外来内容、到点的一轮不给；
- ``handle``：交回的文字只有数字、状态与断言号（外来的进外来账本，卡片上给主人看）；
- ``context``：生效中的盯着（至多 8 行）与原话提到对象的线索（至多 4 行），只含代码生成的文字。
"""

from __future__ import annotations

import json
import logging
import secrets
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.steward.domain.intent import said_in
from server.contexts.steward.domain.search_terms import ScrubPolicy, scrub
from server.contexts.steward.extensions import ContextLines, PlannerTool
from server.contexts.steward.inquiry.adapters import documents as store
from server.contexts.steward.inquiry.adapters.permits import PERMIT_TTL, Permit, grant, revoke
from server.contexts.steward.inquiry.application.commands import shelved_event
from server.contexts.steward.inquiry.application.report import (
    BUDGET_TEXT,
    NO_OUTSIDE_TEXT,
    card_of,
    planner_text,
)
from server.contexts.steward.inquiry.application.run import RunPlan
from server.contexts.steward.inquiry.domain import model as m
from server.contexts.steward.inquiry.domain.gaps import ProfileGap
from server.contexts.steward.inquiry.forms import OPEN, Term
from server.kernel.errors import PlatformError
from server.kernel.models.ports import UsagePurpose
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import TurnHandle
    from server.contexts.steward.inquiry.application.deps import InquiryDeps
    from server.contexts.steward.inquiry.application.judge import GapJudge
    from server.contexts.steward.inquiry.application.research import Research
    from server.contexts.steward.inquiry.application.run import OnceRunner
    from server.contexts.steward.inquiry.domain.gaps import GapVerdict
    from server.kernel.models.ports import UsageBudget
    from server.kernel.scope import Scope

_log = logging.getLogger(__name__)
NAME = "inquiry"
CHECK = "inquiry_check"
RESEARCH = "inquiry_research"
RULES = (
    "- 到外面查只用 inquiry_check（一面）或 inquiry_research（要调研）；工具不在就说明这句不该到外面查，"
    "别用 web_search 绕。查到的一律说成待核实，附出处，两处说法一致也还是待核实。主人要盯着的，用 "
    "inquiry.open 的 kind=watch，说清会盯到哪天、没变化不打扰、不替他下单。"
)
MAX_WATCH_LINES = 8
MAX_LEAD_LINES = 4


class CheckArgs(BaseModel):
    """``inquiry_check``：查一件事的一面。"""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=120)
    subject: str = Field("", max_length=40)
    aspect: str = Field("", max_length=20)
    terms: list[Term] = Field(min_length=1, max_length=3)


class ResearchArgs(BaseModel):
    """``inquiry_research``：要费工夫的背景调查，派调研匠人。"""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=120)
    subject: str = Field("", max_length=40)
    brief: str = Field(min_length=1, max_length=600)


def _dump(v: GapVerdict) -> str:
    """判定 → 本轮进度里的一段 JSON。"""
    return json.dumps({
        "kind": v.kind, "urgency": v.urgency, "subject": v.subject,
        "watch": v.watch, "rule": v.rule, "background": v.background,
        "subject_kind": v.subject_kind,
    }, ensure_ascii=False)


def _verdict(turn: TurnHandle) -> dict[str, Any] | None:
    """本轮记下的判定；没有为 None。"""
    raw = turn.recall("verdict")
    return None if raw is None else dict(json.loads(raw))


def _outside(v: dict[str, Any] | None) -> bool:
    """判定说这句该在当轮到外面查（后台自动补全不走当轮同步工具）。"""
    return (v is not None and v["kind"] in ("owner_asked", "gap")
            and v["urgency"] == "now" and not v.get("background", False))


def _profile_query(gap: ProfileGap) -> tuple[str, str, list[str]]:
    """为空档案组织或带公开职业语境的人物构造问题、维度与基础检索词。"""
    if gap.kind == "organization":
        return (
            f"了解{gap.subject}的基础信息与主营业务"[:120],
            "简介",
            [f"{gap.subject} 简介 主营业务"[:60], f"{gap.subject} 官网"[:60]],
        )
    if gap.context:
        return (
            f"了解{gap.context}{gap.subject}的公开背景与职务"[:120],
            "背景",
            [f"{gap.subject} {gap.context}"[:60]],
        )
    return (
        f"了解{gap.subject}的公开职业背景"[:120],
        "背景",
        [f"{gap.subject} 简介 职位"[:60]],
    )


class InquiryExtension:
    """管家扩展 ``inquiry``。"""

    name = NAME

    def __init__(self, *, deps: InquiryDeps, judge: GapJudge, runner: OnceRunner,
                 research: Research, budget: Callable[[], UsageBudget]) -> None:
        """注入共用依赖、缺口判定、一次性查证的跑法、调研与预算。"""
        self._d = deps
        self._judge = judge
        self._runner = runner
        self._research = research
        self._budget = budget

    def rules(self) -> str:
        """接在规划规则后面的一段。"""
        return RULES

    # ---- 领会之后 ----

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """判这一句要不要到外面查；结论记进本轮进度，交回一句判定文字。"""
        text = turn.owner_text
        if not text.strip():
            return None
        v = await self._judge.judge(
            turn.scope, text, people=intent.people, organizations=intent.organizations,
            tainted=turn.tainted, search_connected=await self._d.search.connected(turn.scope))
        await turn.remember("verdict", _dump(v))
        if v.background:
            turn.limit_outside()
            return await self._launch_background(turn, intent, v)
        await self._permit(turn, intent, v)
        if not v.outside and v.kind != "no_outside":
            # 不该现在到外面查（不查、随口一提）：L8 的 web_search 也不给（安全评审 S1）。
            # 现在要查、或搜索没接时留着它：搜索用不了时 L8 收口照实说「没法到外面查」并记待核实，
            # 那是第一版由代码保证的；现在要查时规则让管家只用本线的工具（设计稿第 8 节 C12）
            turn.limit_outside()
        if v.kind == "none":
            return None
        if v.kind == "no_outside":
            await self._note(turn, v, urgency="now")
            if v.announce:
                return f"查证判定：要到外面查，但没接联网搜索。回复里明说「{NO_OUTSIDE_TEXT}」，" \
                       "已记成待核实的线索。"
            return "查证判定：要到外面查，但没接联网搜索；记成线索了，回复里不用提。"
        if v.urgency == "lead":
            await self._note(turn, v, urgency="lead")
            return "查证判定：随口一提、不紧迫：记成线索了，不去查，回复里不用提。"
        return self._now_text(turn, v)

    async def _launch_background(self, turn: TurnHandle, intent: Intent,
                                 v: GapVerdict) -> str:
        """管家主动为信息不全的公开组织/人物发起后台异步查证（用完即撤销本轮许可令牌）。"""
        gaps: list[ProfileGap] = []
        if v.subject and v.subject_kind in ("organization", "person"):
            gaps.append(ProfileGap(v.subject, v.subject_kind, v.context))
        gaps.extend(v.extra_gaps)
        if not gaps:
            await revoke(self._d.storage(), turn.scope)
            return ""
        storage = self._d.storage()
        token = secrets.token_hex(8)
        await grant(storage, turn.scope, Permit(
            owner_text=turn.owner_text, people=tuple(intent.people), watch=False,
            expires_at=self._d.clock() + PERMIT_TTL, message_id=turn.message_id, token=token))
        opened: list[tuple[str, str]] = []
        try:
            for gap in gaps:
                question, aspect, terms = _profile_query(gap)
                payload: dict[str, Any] = {
                    "question": question, "subject": gap.subject, "subject_kind": gap.kind,
                    "aspect": aspect, "kind": "once", "urgency": "now", "terms": terms,
                    "trigger": "gap", "background": token,
                }
                res = await turn.run(OPEN, payload, labels=turn.labels())
                if res.ok and res.data.get("state") == "open":
                    opened.append((gap.subject, str(res.data["id"])))
        finally:
            await revoke(storage, turn.scope)
        if opened:
            names = "、".join(name for name, _ in opened)
            ids = "、".join(iid for _, iid in opened)
            return (f"查证判定：记忆中尚无「{names}」的基础档案，已在后台自动发起公开资料补全"
                    f"（{ids}），查到后会以待核实卡片回报并写入档案；本轮正常回复主人即可。")
        return "查证判定：实体基础档案待补，因今日主动查证配额已满先记为线索；回复里不用提。"

    async def _permit(self, turn: TurnHandle, intent: Intent, v: GapVerdict) -> None:
        """判成现在要查就写本轮的出网许可（带主人原话与领会的人名），否则删掉旧的。"""
        storage = self._d.storage()
        if v.outside:
            token = secrets.token_hex(8)
            await turn.remember("token", token)
            await grant(storage, turn.scope, Permit(
                owner_text=turn.owner_text, people=tuple(intent.people), watch=v.watch,
                expires_at=self._d.clock() + PERMIT_TTL, message_id=turn.message_id,
                token=token))
        else:
            await revoke(storage, turn.scope)

    def _now_text(self, turn: TurnHandle, v: GapVerdict) -> str:
        """现在就查的判定文字：判定、对象、预算、可用的工具。"""
        who = "主人要查" if v.kind == "owner_asked" else "明摆着要查"
        sec = self._d.section
        parts = [f"查证判定：{who}（{v.subject or '这件事'}）。可以用 {CHECK} 到外面查一面"
                 f"（本轮一次，至多搜 {sec.max_searches} 次、读 {sec.max_reads} 页）"]
        if turn.commission_id is not None:
            parts.append(f"要费工夫的背景调查用 {RESEARCH} 派调研匠人")
        if v.watch:
            parts.append(f"主人要盯着：用 {OPEN} 的 kind=watch")
        return "；".join(parts) + "。"

    async def _note(self, turn: TurnHandle, v: GapVerdict, *, urgency: str) -> None:
        """记一条线索（不急的、或没接搜索的）。"""
        payload: dict[str, Any] = {
            "question": turn.owner_text[:120], "subject": v.subject,
            "subject_kind": v.subject_kind, "kind": "once",
            "urgency": urgency, "trigger": "owner_asked" if v.kind == "owner_asked" else "gap"}
        result = await turn.run(OPEN, payload, labels=turn.labels())
        if not result.ok:
            _log.warning("线索没记成（%s）", result.reason or "被拒")

    # ---- 工具 ----

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """只按本轮判定给；染了外来内容、到点的一轮不给。"""
        if turn.tainted or turn.scheduled or not _outside(_verdict(turn)):
            return []
        tools = [PlannerTool(CHECK, "到外面查一件事的一面：给问题、对象、哪一面与至多 3 条搜索词；"
                             "查到的记成待核实，结果在卡片上", CheckArgs)]
        if turn.commission_id is not None:
            tools.append(PlannerTool(RESEARCH, "要费工夫的背景调查（多方面）：派调研匠人去查公开"
                                     "信息，交代写清要查什么、每条标明出处", ResearchArgs))
        return tools

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """执行本扩展的一个工具。"""
        if tool == CHECK and isinstance(arguments, CheckArgs):
            return await self._check(turn, arguments)
        if tool == RESEARCH and isinstance(arguments, ResearchArgs):
            return await self._dispatch(turn, arguments)
        return f"没有工具 {tool}。"

    async def _check(self, turn: TurnHandle, args: CheckArgs) -> str:
        """当轮快查一次。"""
        v = _verdict(turn)
        if turn.recall("checked") is not None:
            return "这一轮已经查过了。"
        if not _outside(v):
            return "这一句不该到外面查。"
        assert v is not None
        purpose = UsagePurpose.OWNER_TASK if v["kind"] == "owner_asked" \
            and turn.commission_id is not None else UsagePurpose.VERIFICATION
        if purpose is UsagePurpose.VERIFICATION and not await self._admitted(turn):
            await self._shelve_new(turn, args, v, "budget")
            await turn.remember("checked", "budget")
            return BUDGET_TEXT if v["kind"] == "owner_asked" \
                else "用量快到上限，这件先记成线索；回复里不用提。"
        # 先取清洗依据：取不全就别开（开了没人跑会一直停在 open）
        policy = await self._policy(turn)
        lead = await self._lead_for(turn.scope, turn.owner_text)
        payload: dict[str, Any] = {
            "question": args.question, "subject": args.subject or v["subject"],
            "subject_kind": v.get("subject_kind", ""),
            "aspect": args.aspect, "kind": "once", "urgency": "now", "terms": args.terms,
            "trigger": v["kind"], "inline": turn.recall("token")}
        if lead is not None:
            payload["from_lead"] = lead
        result = await turn.run(OPEN, payload, labels=turn.labels())
        if not result.ok:
            return "查证没开成（被拒了）。"
        await turn.remember("checked", str(result.data["id"]))
        if result.data["state"] == "shelved":
            return "这件没去外面查，记成了线索；回复里不用提。"
        return await self._run(turn, str(result.data["id"]), purpose, policy)

    async def _admitted(self, turn: TurnHandle) -> bool:
        """``VERIFICATION`` 开跑前先问预算。"""
        verdict = await self._budget().admit(turn.butler_scope, UsagePurpose.VERIFICATION)
        return verdict.allowed

    async def _run(self, turn: TurnHandle, inquiry_id: str, purpose: UsagePurpose,
                   policy: ScrubPolicy) -> str:
        """跑快查，记进记忆，卡片给主人，文字给规划。"""
        ext = Label(turn.scope.compartment, "external")

        async def record(payload: dict[str, Any]) -> str | None:
            """经本轮派 ``memory.record``（管家、外部标签）。"""
            res = await turn.run("memory.record", payload, labels=turn.labels(ext))
            return str(res.data["id"]) if res.ok and "id" in res.data else None

        plan = RunPlan(purpose=purpose,
                       commission_id=turn.commission_id
                       if purpose is UsagePurpose.OWNER_TASK else None,
                       labels=turn.labels(), timeout=self._d.section.check_timeout_seconds,
                       record=record, on_page=turn.add_external)
        out = await self._runner.run(turn.butler_scope, inquiry_id, policy, plan)
        if out is None:
            return "这件查证已经不在了（可能被取消）。"
        inq, _ = out
        if inq.state == "shelved":
            return f"联网搜索用不了；回复里照实说{NO_OUTSIDE_TEXT}，记成了待核实的线索。"
        turn.add_card(card_of(inq))
        return planner_text(inq)

    async def _policy(self, turn: TurnHandle) -> ScrubPolicy:
        """这一轮的清洗依据（领会出的人名也算认识的人）。"""
        people = turn.intent.people if turn.intent is not None else []
        return await self._d.policies.policy(turn.scope, turn.owner_text, people)

    async def _shelve_new(self, turn: TurnHandle, args: CheckArgs, v: dict[str, Any],
                          reason: m.ShelvedReason) -> None:
        """不搜，直接记一条搁下的线索（没去外面，不发 ``InquiryOpened``、不上舞台）。"""
        policy = await self._policy(turn)
        terms = tuple(t for t in (scrub(x, policy).query for x in args.terms) if t)
        inq = m.Inquiry(
            id=m.new_inquiry_id(), kind="once", urgency="now", trigger=v["kind"],
            question=args.question, subject=args.subject or v["subject"], aspect=args.aspect,
            terms=terms, state="shelved", shelved_reason=reason, opened_at=self._d.clock(),
            max_searches=self._d.section.max_searches, source_message_id=turn.message_id)
        await store.create(self._d.storage(), turn.scope, inq, [shelved_event(inq, reason)])

    async def _dispatch(self, turn: TurnHandle, args: ResearchArgs) -> str:
        """派调研匠人（本轮有委托才给这个工具）。"""
        if turn.commission_id is None:
            return "这一轮没有委托，派不了调研匠人。"
        if turn.recall("researched") is not None:
            return "这一轮已经派过调研了。"
        v = _verdict(turn)
        if not _outside(v):
            return "这一句不该到外面查。"
        assert v is not None
        brief = scrub(args.brief, await self._policy(turn), max_len=600)
        if not brief.query:
            return "交代清洗后空了（不能带别人的私事），没派。"
        result = await turn.run(OPEN, {
            "question": args.question, "subject": args.subject, "kind": "once",
            "urgency": "now", "terms": [args.question[:60]], "trigger": v["kind"],
            "inline": turn.recall("token")}, labels=turn.labels())
        if not result.ok:
            return "查证没开成（被拒了）。"
        inquiry_id = str(result.data["id"])
        if result.data["state"] != "open":
            return "这件没去外面查，记成了线索；没派调研。"
        await turn.remember("researched", inquiry_id)
        try:
            await self._research.dispatch(turn.butler_scope, inquiry_id, brief=brief.query,
                                          commission_id=turn.commission_id,
                                          matter_id=turn.matter_id, labels=turn.labels())
        except (ValueError, PlatformError) as exc:
            _log.warning("调研匠人没派成（%s）", type(exc).__name__)
            await self._fail(turn.scope, inquiry_id)
            return "调研匠人现在派不了；可以先用 inquiry_check 查一面。"
        return f"派了调研匠人（查证 {inquiry_id}），交回来后查到的会记成待核实。"

    async def _fail(self, scope: Scope, inquiry_id: str) -> None:
        """派工失败：查证记成失败。"""
        now = self._d.clock()
        await store.update(self._d.storage(), scope, inquiry_id,
                           lambda cur: m.fail(cur, now) if cur.state in m.LIVE else None)

    # ---- 上下文 ----

    async def _lead_for(self, scope: Scope, owner_text: str) -> str | None:
        """原话提到对象的、还没查的线索（最新的一条）。"""
        for inq in await self._leads(scope, owner_text):
            return inq.id
        return None

    async def _leads(self, scope: Scope, owner_text: str) -> list[m.Inquiry]:
        """原话提到对象的没查的线索，最新的在前。"""
        found = await store.query(self._d.storage().documents, scope,
                                  where={"state": "shelved", "shelved_reason": "not_urgent"})
        return [i for i in found if i.subject and said_in(i.subject, owner_text)]

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """生效中的盯着与原话提到对象的线索；只含代码生成的次数、日期与状态。"""
        docs = self._d.storage().documents
        watches = await store.query(docs, scope, where={"kind": "watch",
                                                        "state": {"$in": ["open", "running"]}})
        tz = ZoneInfo((await self._d.profiles().profile(scope)).timezone)
        lines = [_watch_line(w, tz) for w in watches[:MAX_WATCH_LINES]]
        lines += [f"线索：{i.question[:60]}（还没查）"
                  for i in (await self._leads(scope, owner_text))[:MAX_LEAD_LINES]]
        if not lines:
            return None
        return ContextLines("查证", tuple(line[:200] for line in lines),
                            (Label(scope.compartment, "owner"),))


def _watch_line(inq: m.Inquiry, tz: ZoneInfo) -> str:
    """一条盯着：对象、查了几次、变没变、下次哪天（不放任何取值）。"""
    w = inq.watch
    assert w is not None
    what = (inq.subject + inq.aspect) or inq.question[:30]
    moved = "没有变化" if w.changes == 0 else f"变化 {w.changes} 次"
    nxt = "" if w.next_check_at is None else \
        f"；下次 {w.next_check_at.astimezone(tz).month}月{w.next_check_at.astimezone(tz).day}日"
    return f"盯着：{what}；已查 {w.checks} 次，{moved}{nxt}"


__all__ = ["CHECK", "NAME", "RESEARCH", "RULES", "CheckArgs", "InquiryExtension",
           "ResearchArgs"]
