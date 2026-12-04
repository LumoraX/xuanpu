"""对外命令与查询的入参模型（契约稿第 13.2 节）：表单与管家同一个入参。

收件人既收 ``[{contact_id, said_as}]`` 也收逗号分隔的联系人号（表单只交回文字）；邀请的起止既收
平铺的 ``start``、``end``、``location``，也收管家给的 ``invite: {title, start, end, location}``
（标题并进主题）。时间一律带时区。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator

Channel = Literal["mail", "message", "invite"]
"""对外渠道。"""


def _label(zh: str, en: str, **extra: Any) -> dict[str, Any]:
    """字段的 ``json_schema_extra``：中英文案。"""
    return {"label": {"zh": zh, "en": en}, **extra}


def _aware(value: datetime | None) -> datetime | None:
    """时间必须带时区。"""
    if value is not None and value.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return value


OptionalTime = Annotated[datetime | None, AfterValidator(_aware)]
"""可空的带时区时间。"""


class Input(BaseModel):
    """入参基类：多出字段报错。"""

    model_config = ConfigDict(extra="forbid")


class RecipientIn(Input):
    """一个收件人：联系人号与主人对他的叫法（按号选的可以不给叫法）。"""

    contact_id: str = Field(min_length=1, max_length=200)
    said_as: str = Field("", max_length=100)


def _split_recipients(value: Any) -> Any:
    """逗号分隔的文字、字串列表都转成 ``[{contact_id}]``；字典列表原样交给模型校验。"""
    if isinstance(value, str):
        value = value.split(",")
    if isinstance(value, list | tuple):
        return [{"contact_id": v.strip()} if isinstance(v, str) else v for v in value
                if not (isinstance(v, str) and not v.strip())]
    return value


Recipients = Annotated[list[RecipientIn], BeforeValidator(_split_recipients)]
"""收件人列表。"""


def _flatten_invite(data: Any) -> Any:
    """``invite: {title, start, end, location}`` 平铺成 ``start``、``end``、``location``，标题并进主题。"""
    if not isinstance(data, dict) or "invite" not in data:
        return data
    flat = dict(data)
    invite = flat.pop("invite")
    if invite is None:
        return flat
    if not isinstance(invite, dict):
        raise ValueError("invite 要写成 {title, start, end, location}")
    for key in ("start", "end", "location"):
        if key in invite:
            flat.setdefault(key, invite[key])
    if invite.get("title") is not None:
        flat.setdefault("subject", invite["title"])
    return flat


class ContentFields(Input):
    """拟稿内容的公共字段（建稿、主人不带拟稿直接发）。"""

    cc: Recipients = Field(default_factory=list, max_length=20)
    subject: str | None = Field(None, max_length=200, json_schema_extra=_label(
        "主题（邀请的标题）", "Subject (invite title)"))
    body: str = Field("", max_length=20_000, json_schema_extra=_label(
        "正文", "Body", multiline=True))
    start: OptionalTime = Field(None, json_schema_extra=_label("会议开始", "Meeting starts"))
    end: OptionalTime = Field(None, json_schema_extra=_label("会议结束", "Meeting ends"))
    location: str | None = Field(None, max_length=200, json_schema_extra=_label(
        "地点", "Location"))
    in_reply_to: str | None = Field(None, max_length=500, json_schema_extra=_label(
        "回复哪封（外部编号）", "In reply to (external id)"))
    deadline: OptionalTime = Field(None, json_schema_extra=_label("期限", "Deadline"))
    locale: Literal["zh", "en"] | None = Field(None, json_schema_extra=_label(
        "语言", "Language"))

    @model_validator(mode="before")
    @classmethod
    def _invite(cls, data: Any) -> Any:
        """管家给的嵌套邀请平铺开。"""
        return _flatten_invite(data)


class CreateDraft(ContentFields):
    """``outbound.create_draft``：拟一份稿。"""

    channel: Channel = Field(json_schema_extra=_label("渠道", "Channel"))
    to: Recipients = Field(min_length=1, max_length=20)


class SendInput(ContentFields):
    """``outbound.send_*``：管家带 ``draft_id`` 与 ``draft_version``；主人可以不带拟稿、带整份内容（当场建稿）。

    ``draft_version`` 把这次过闸绑定到那一版：钩子按它算事实，门后执行时管家在此之后改过稿就不发
    （主人改过的照发最新一版，稿第 5.2 节）。管家发送必带；主人不带就按当前版本。
    """

    draft_id: str | None = Field(None, max_length=64, json_schema_extra=_label(
        "拟稿", "Draft", ref="outbound.draft"))
    draft_version: int | None = Field(None, ge=1, json_schema_extra=_label(
        "拟稿版本", "Draft version"))
    to: Recipients = Field(default_factory=list, max_length=20)


class EditDraft(Input):
    """``outbound.edit_draft``：改稿，只改给了的字段；``expected_version`` 防止改到别人改过的。"""

    draft_id: str = Field(max_length=64, json_schema_extra=_label(
        "拟稿", "Draft", ref="outbound.draft"))
    expected_version: int = Field(ge=1, json_schema_extra=_label("当前版本", "Current version"))
    to: Recipients | None = Field(None, min_length=1, max_length=20)
    cc: Recipients | None = Field(None, max_length=20)
    subject: str | None = Field(None, max_length=200, json_schema_extra=_label(
        "主题（邀请的标题）", "Subject (invite title)"))
    body: str | None = Field(None, max_length=20_000, json_schema_extra=_label(
        "正文", "Body", multiline=True))
    start: OptionalTime = Field(None, json_schema_extra=_label("会议开始", "Meeting starts"))
    end: OptionalTime = Field(None, json_schema_extra=_label("会议结束", "Meeting ends"))
    location: str | None = Field(None, max_length=200, json_schema_extra=_label(
        "地点", "Location"))
    deadline: OptionalTime = Field(None, json_schema_extra=_label("期限", "Deadline"))
    locale: Literal["zh", "en"] | None = Field(None, json_schema_extra=_label(
        "语言", "Language"))


class DraftRef(Input):
    """只带拟稿号的命令：``outbound.discard_draft``、``outbound.cancel_invite``。"""

    draft_id: str = Field(max_length=64, json_schema_extra=_label(
        "拟稿", "Draft", ref="outbound.draft"))


class RespondInvite(Input):
    """``outbound.respond_invite``：回一份收到的邀请；附言只能是主人的话。"""

    invitation_id: str = Field(max_length=64, json_schema_extra=_label(
        "邀请", "Invitation", ref="outbound.invitation"))
    response: Literal["accepted", "declined", "tentative"] = Field(
        json_schema_extra=_label("答复", "Response"))
    said_as: str = Field("", max_length=100, json_schema_extra=_label(
        "你怎么称呼组织者", "What you call the organizer"))
    note: str | None = Field(None, max_length=500, json_schema_extra=_label(
        "附言", "Note", multiline=True))


class DraftsParams(Input):
    """查询 ``outbound.drafts``。"""

    state: Literal["draft", "pending", "sent", "failed", "discarded", "all"] = "all"
    limit: int = Field(50, ge=1, le=200)


class InvitationsParams(Input):
    """查询 ``outbound.invitations``。"""

    state: Literal["needs_action", "answered", "unknown", "all"] = "all"
    limit: int = Field(50, ge=1, le=200)


class SentParams(Input):
    """查询 ``outbound.sent``。"""

    limit: int = Field(50, ge=1, le=200)


__all__ = [
    "Channel",
    "ContentFields",
    "CreateDraft",
    "DraftRef",
    "DraftsParams",
    "EditDraft",
    "InvitationsParams",
    "RecipientIn",
    "RespondInvite",
    "SendInput",
    "SentParams",
]
