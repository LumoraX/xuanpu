"""管家对外扩展的两个规划工具与交给模型的固定文字（N1 稿第 5.8 节）。

- ``outbound_send``：发消息、邮件、邀请；``to`` 写主人对对方的叫法，``if_no_reply`` 必填（到时还没回
  打算怎么办，没说好就不给久不回）；``reply_to`` 是解析器抽出的值引用 ``ext:n.<字段>``（那封的消息号）。
- ``outbound_reply_invite``：回一份收到的会议邀请；按组织者的叫法与日期找，没有 ``if_no_reply``
  （回应外来条目久不回不碰）。

交给模型的文字只由本模块的函数拼：发送只有「已发出」「先给主人看」「没发出去」三种；不回显正文以外的
外来内容（邀请标题、对方原话一个字都不出现）。
"""

from __future__ import annotations

from datetime import date, datetime, tzinfo
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from server.contexts.steward.extensions import PlannerTool

SEND_TOOL = "outbound_send"
"""发送工具名。"""
REPLY_TOOL = "outbound_reply_invite"
"""回邀请工具名。"""

Channel = Literal["mail", "message", "invite"]
"""对外渠道。"""
SilencePlan = Literal["do", "skip"]
"""到时还没回打算怎么办：发 / 不发。"""
Reply = Literal["accepted", "declined", "tentative"]
"""回邀请的答复。"""

_REPLY_WORDS: dict[str, str] = {"accepted": "接受", "declined": "拒绝", "tentative": "待定"}


class Base(BaseModel):
    """入参基类：多出字段报错。"""

    model_config = ConfigDict(extra="forbid")


class InviteArgs(Base):
    """邀请的标题与起止。"""

    title: str = Field(min_length=1, max_length=200)
    start: AwareDatetime
    end: AwareDatetime
    location: str | None = Field(None, max_length=200)


class SendArgs(Base):
    """``outbound_send`` 的入参。"""

    channel: Channel
    to: list[str] = Field(min_length=1, max_length=20,
                          description="主人对对方的叫法，如「老张」；不要写地址")
    cc: list[str] = Field(default_factory=list, max_length=20)
    subject: str | None = Field(None, max_length=200)
    body: str = Field("", max_length=20_000)
    invite: InviteArgs | None = None
    reply_to: str | None = Field(None, pattern=r"^ext:\d+\.[A-Za-z0-9_.]+$",
                                 description="回哪封：那封消息号的值引用 ext:n.<字段>"
                                             "（先调 read_external 拿到）")
    deadline: AwareDatetime | None = None
    locale: Literal["zh", "en"] | None = None
    if_no_reply: SilencePlan = Field(description="到时主人还没回我，打算发（do）还是不发（skip）")


class ReplyInviteArgs(Base):
    """``outbound_reply_invite`` 的入参。"""

    organizer: str = Field(min_length=1, max_length=40, description="主人对组织者的叫法")
    on: date | None = Field(None, description="会议那天（主人的时区）；不知道就不给")
    response: Reply
    note: str | None = Field(None, max_length=500, description="附言，只能是主人的原话")


def planner_tools() -> list[PlannerTool]:
    """两个工具。"""
    return [
        PlannerTool(SEND_TOOL, "替主人发消息、邮件或会议邀请：先拟稿再发送；"
                    "to 写主人对对方的叫法，if_no_reply 说好到时主人还没回打算发不发。", SendArgs),
        PlannerTool(REPLY_TOOL, "回复主人收到的会议邀请：按组织者的叫法与日期找那份邀请。",
                    ReplyInviteArgs),
    ]


RULES = "\n".join((
    "- 发消息、邮件、邀请用 outbound_send，它就是先 outbound.create_draft 再发送；to 写主人对对方的叫法。",
    "- 回复收到的会议邀请用 outbound_reply_invite。",
    "- 邮件和消息发出去撤不回，回复主人时不要说「可以撤回」。",
))
"""接在规划规则后面的三句。"""


def _when(raw: str | None, tz: tzinfo) -> str | None:
    """载荷里的时间字串 → 主人时区的「12月5日 09:00」；没有为 ``None``。"""
    if raw is None:
        return None
    at = datetime.fromisoformat(raw).astimezone(tz)
    return f"{at.month}月{at.day}日 {at:%H:%M}"


def no_such_person(name: str) -> str:
    """认人 0 个。"""
    return f"通讯录与记忆里没有叫「{name}」的人。"


def ambiguous(count: int) -> str:
    """认人多个。"""
    return f"对得上 {count} 个，请主人说全名。"


def sent_text(signed_as: object) -> str:
    """发出去了：以谁的名义。"""
    who = "管家" if signed_as in ("butler", "butler_unconfirmed") else "主人"
    return f"已发出（以{who}的名义）。"


def waiting_text(reason: str | None, wait_until: str | None, plan: SilencePlan | None,
                 tz: tzinfo) -> str:
    """停在门前：理由与到点打算。"""
    at = _when(wait_until, tz)
    if at is None:
        tail = "主人不回就一直等着，不动手"
    else:
        tail = f"到 {at} 未回我会{'发' if plan == 'do' else '不发'}"
    return f"先给主人看：{reason or '要主人定'}；{tail}。"


def failed_text(code: str) -> str:
    """没发出去：原因码。"""
    return f"没发出去：{code}。"


def replied_text(response: str) -> str:
    """回邀请办成了。"""
    return f"已回复邀请：{_REPLY_WORDS.get(response, response)}。"


def reply_failed_text(code: str) -> str:
    """回邀请没办成。"""
    return f"没回成：{code}。"


def invitations_text(spans: list[tuple[datetime, datetime]], tz: tzinfo) -> str:
    """零个或多个对得上的邀请：只说个数与起止，让模型问主人。"""
    if not spans:
        return "对得上 0 个在等回复的邀请，请问主人是哪一个会。"
    times = "、".join(f"{_when(s.isoformat(), tz)}–{e.astimezone(tz):%H:%M}" for s, e in spans)
    return f"对得上 {len(spans)} 个在等回复的邀请（{times}），请问主人是哪一个。"


__all__ = [
    "REPLY_TOOL",
    "RULES",
    "SEND_TOOL",
    "InviteArgs",
    "ReplyInviteArgs",
    "SendArgs",
    "ambiguous",
    "failed_text",
    "invitations_text",
    "no_such_person",
    "planner_tools",
    "replied_text",
    "reply_failed_text",
    "sent_text",
    "waiting_text",
]
