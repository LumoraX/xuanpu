"""管家的对外扩展 ``OutboundExtension``（N1 稿第 5.8 节；契约稿第 6 节）。

- ``outbound_send``：逐个认人（0 个、多个都不建稿，回一句让模型问主人）→ ``TurnHandle.run`` 建稿 →
  ``run(send_*, {draft_id, draft_version}, on_silence=if_no_reply)``（版本绑定这次批准）。停在门前时加一张 ``DraftCard``（等我卡由
  ``TurnHandle.run`` 自动加）。``reply_to`` 是解析器抽出的值引用，经 ``TurnHandle.resolve`` 换成那封的
  消息号，进拟稿的 ``in_reply_to`` 与 ``answers``，外来标签随之进标签（外来内容引起的发送照样停在门前、
  不给久不回）。
- ``outbound_reply_invite``：按组织者的叫法认人，在在等回复的邀请里按组织者与日期找，恰好一个才派
  ``respond_invite``；零个或多个只把个数与起止交给模型。停在门前时把判定号记到邀请上
  （``OutboundApi.note_reply_pending``），日程开始后过期扫描据此收回。
- ``rules()`` 三句；``context()``、``on_intent()`` 交回 ``None``：不往规划上下文里塞外来的邀请标题。

本模块只 import 对外上下文的 ``api.py``；认人用内核的 ``OutboundDirectory``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.contexts.steward.domain.messages import DraftCard
from server.contexts.steward.outbound.tools import (
    RULES,
    ReplyInviteArgs,
    SendArgs,
    ambiguous,
    failed_text,
    invitations_text,
    no_such_person,
    planner_tools,
    replied_text,
    reply_failed_text,
    sent_text,
    waiting_text,
)
from server.kernel.connectors.outbound import ChannelNotConnected
from server.kernel.errors import InvalidRequestError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import tzinfo

    from pydantic import BaseModel

    from server.contexts.outbound.api import OutboundApi
    from server.contexts.steward.domain.intent import Intent
    from server.contexts.steward.extensions import ContextLines, PlannerTool, TurnHandle
    from server.kernel.commands import CommandResult
    from server.kernel.connectors.outbound import OutboundChannel, OutboundDirectory
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope

CREATE = "outbound.create_draft"
"""建稿命令。"""
RESPOND = "outbound.respond_invite"
"""回邀请命令。"""
PREVIEW_CHARS = 500
"""拟稿卡里正文预览的字数。"""


def _code(result: CommandResult) -> str:
    """没办成的原因码：处理函数给的错误码，没有就用总线或闸门的理由。"""
    code = result.data.get("error_code")
    return str(code) if code else (result.reason or "unknown")


REPLY_REF_UNKNOWN = "reply_to 引用不认识，先调 read_external 拿到那封的消息号引用"
"""``reply_to`` 的值引用不认识时交给模型的原因。"""


def _reply_target(turn: TurnHandle, ref: str) -> tuple[str, tuple[Label, ...]] | None:
    """回哪封：解析器抽出的值引用 ``ext:n.<字段>`` → 那封的消息号与它的标签（经 ``TurnHandle.resolve``）。

    引用不认识（``InvalidRequestError``）交回 ``None``，由调用方告诉模型先调 ``read_external``。
    """
    try:
        payload, labels = turn.resolve({"in_reply_to": {"$ext": ref}})
    except InvalidRequestError:
        return None
    return str(payload["in_reply_to"]), labels


class OutboundExtension:
    """``StewardExtension`` 的对外实现；见模块说明。"""

    name = "outbound"

    def __init__(self, *, api: Callable[[], OutboundApi],
                 directory: Callable[[], OutboundDirectory | None],
                 profiles: Callable[[], OwnerProfiles],
                 preview_chars: int = PREVIEW_CHARS) -> None:
        """注入对外接口、认人目录（没接上交回 ``None``）、主人资料（取时区）与预览字数。"""
        self._api = api
        self._directory = directory
        self._profiles = profiles
        self._preview = preview_chars

    def rules(self) -> str:
        """三句规则。"""
        return RULES

    def planner_tools(self, turn: TurnHandle) -> Sequence[PlannerTool]:
        """两个工具。"""
        return planner_tools()

    async def context(self, scope: Scope, owner_text: str) -> ContextLines | None:
        """不往规划上下文里放东西。"""
        return None

    async def on_intent(self, turn: TurnHandle, intent: Intent) -> str | None:
        """领会之后不说话。"""
        return None

    async def handle(self, turn: TurnHandle, tool: str, arguments: BaseModel) -> str:
        """执行一个工具；交回给模型看的文字（不含外来原文）。"""
        if isinstance(arguments, SendArgs):
            return await self._send(turn, arguments)
        if isinstance(arguments, ReplyInviteArgs):
            return await self._reply(turn, arguments)
        raise ValueError(f"对外扩展没有工具 {tool}")

    # ---- 共用 ----

    def _require_directory(self, channel: OutboundChannel) -> OutboundDirectory:
        """认人目录；没接上抛 ``ChannelNotConnected``（登记表化成一句带错误码的话）。"""
        directory = self._directory()
        if directory is None:
            raise ChannelNotConnected(channel, "对外目录还没接上")
        return directory

    async def _tz(self, scope: Scope) -> tzinfo:
        """主人的时区。"""
        return ZoneInfo((await self._profiles().profile(scope)).timezone)

    async def _recipients(self, turn: TurnHandle, names: Sequence[str],
                          channel: OutboundChannel) -> list[dict[str, str]] | str:
        """逐个称呼认人；有一个认不出或认出多个就交回给模型的那句话（不建稿）。"""
        directory = self._require_directory(channel)
        out: list[dict[str, str]] = []
        for said in names:
            found = await directory.resolve(turn.scope, said, channel=channel)
            if not found:
                return no_such_person(said)
            if len(found) > 1:
                return ambiguous(len(found))
            out.append({"contact_id": found[0].contact_id, "said_as": said})
        return out

    # ---- 发送 ----

    def _draft_payload(self, turn: TurnHandle, args: SendArgs, to: list[dict[str, str]],
                       cc: list[dict[str, str]]) -> tuple[dict[str, Any], tuple[Label, ...]] | None:
        """建稿入参与额外的标签（回哪封时那封的外来标签）；``reply_to`` 引用不认识为 ``None``。"""
        payload: dict[str, Any] = {"channel": args.channel, "to": to, "cc": cc, "body": args.body}
        if args.subject is not None:
            payload["subject"] = args.subject
        if args.invite is not None:
            payload["invite"] = {"title": args.invite.title,
                                 "start": args.invite.start.isoformat(),
                                 "end": args.invite.end.isoformat(),
                                 "location": args.invite.location}
        if args.deadline is not None:
            payload["deadline"] = args.deadline.isoformat()
        if args.locale is not None:
            payload["locale"] = args.locale
        extra: tuple[Label, ...] = ()
        if args.reply_to is not None:
            target = _reply_target(turn, args.reply_to)
            if target is None:
                return None
            payload["in_reply_to"], extra = target
        return payload, extra

    async def _send(self, turn: TurnHandle, args: SendArgs) -> str:
        """``outbound_send``：认人 → 建稿 → 发送。"""
        to = await self._recipients(turn, args.to, args.channel)
        if isinstance(to, str):
            return to
        cc = await self._recipients(turn, args.cc, args.channel)
        if isinstance(cc, str):
            return cc
        built = self._draft_payload(turn, args, to, cc)
        if built is None:
            return failed_text(REPLY_REF_UNKNOWN)
        payload, extra = built
        labels = turn.labels(*extra)
        created = await turn.run(CREATE, payload, labels=labels)
        if not created.ok:
            return failed_text(_code(created))
        draft_id = str(created.data["draft_id"])
        # 带上刚建的版本：批准绑定这一版，之后管家改过就不发（全分支评审 #1）
        send = {"draft_id": draft_id, "draft_version": int(created.data["version"])}
        result = await turn.run(f"outbound.send_{args.channel}", send,
                                labels=labels, on_silence=args.if_no_reply)
        if result.ok:
            return sent_text(result.data.get("signed_as"))
        if not result.waiting:
            return failed_text(_code(result))
        subject = args.subject if args.subject is not None else (
            None if args.invite is None else args.invite.title)
        turn.add_card(DraftCard(draft_id, args.channel, tuple(args.to), subject,
                                args.body[:self._preview], "owner", result.decision_id))
        raw_until = result.data.get("wait_until")
        return waiting_text(result.reason, raw_until if isinstance(raw_until, str) else None,
                            args.if_no_reply, await self._tz(turn.scope))

    # ---- 回邀请 ----

    async def _reply(self, turn: TurnHandle, args: ReplyInviteArgs) -> str:
        """``outbound_reply_invite``：认组织者 → 按组织者与日期找恰好一份 → 派回邀请。"""
        found = await self._require_directory("invite").resolve(turn.scope, args.organizer,
                                                                channel=None)
        if not found:
            return no_such_person(args.organizer)
        ids = {r.contact_id for r in found}
        tz = await self._tz(turn.scope)
        match = [inv for inv in await self._api().waiting_invitations(turn.scope)
                 if inv.organizer_id in ids
                 and (args.on is None or inv.start.astimezone(tz).date() == args.on)]
        if len(match) != 1:
            return invitations_text([(inv.start, inv.end) for inv in match], tz)
        inv = match[0]
        payload: dict[str, Any] = {"invitation_id": inv.id, "response": args.response,
                                   "said_as": args.organizer}
        if args.note is not None:
            payload["note"] = args.note
        result = await turn.run(RESPOND, payload, labels=turn.labels())
        if result.ok:
            return replied_text(args.response)
        if not result.waiting or result.decision_id is None:
            return reply_failed_text(_code(result))
        await self._api().note_reply_pending(turn.scope, inv.id, result.decision_id)
        raw_until = result.data.get("wait_until")
        return waiting_text(result.reason, raw_until if isinstance(raw_until, str) else None,
                            None, tz)


__all__ = ["CREATE", "PREVIEW_CHARS", "RESPOND", "OutboundExtension"]
