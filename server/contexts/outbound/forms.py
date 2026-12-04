"""对外的八条命令与三条查询（契约稿第 13.2 节）：效应、变更、撤回、「更多」的栏目照表。

| 命令 | 效应 / 变更 | 撤回 | 栏目 | 谁能调 |
| --- | --- | --- | --- | --- |
| ``outbound.create_draft`` | ``owner_domain`` / ``create`` | 可撤回（反向丢稿） | ``connections`` | 主人、管家 |
| ``outbound.edit_draft`` | ``owner_domain`` / ``modify`` | 可撤回（改回原样） | ``connections`` | 主人、管家 |
| ``outbound.discard_draft`` | ``owner_domain`` / ``delete`` | 不可撤回 | ``connections`` | 只许主人 |
| ``outbound.send_mail``、``send_message``、``send_invite`` | ``outward`` / ``create`` | — | ``connections`` | 主人、管家（管家必带 ``draft_id``） |
| ``outbound.respond_invite`` | ``commitment`` / ``create`` | — | ``calendar`` | 主人、管家、系统 |
| ``outbound.cancel_invite`` | ``outward`` / ``delete`` | — | ``calendar`` | 只许主人 |

对外的四条与承诺的一条都声明 ``facts`` 钩子（第二版的 OC 命令必填）。收件人在表单里是逗号分隔的
联系人号（表单只交回文字）；管家经扩展工具给 ``[{contact_id, said_as}]``。
"""

from __future__ import annotations

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from server.contexts.outbound.application import commands, replies, sending, views
from server.contexts.outbound.application.inputs import (
    CreateDraft,
    DraftRef,
    DraftsParams,
    EditDraft,
    InvitationsParams,
    RespondInvite,
    SendInput,
    SentParams,
)
from server.kernel.commands import CommandSpec, QuerySpec
from server.kernel.forms import FormField, form_from_model
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from pydantic import BaseModel

    from server.contexts.outbound.application.ports import OutboundPorts
    from server.kernel.commands import Change, FactsHook
    from server.kernel.connectors.outbound import OutboundChannel
    from server.kernel.scope import Scope

RECIPIENT_FIELDS = {
    "to": FormField("to", "text", {"zh": "收件人（联系人号，逗号分隔）",
                                   "en": "To (contact ids, comma separated)"}, True),
    "cc": FormField("cc", "text", {"zh": "抄送（联系人号，逗号分隔）",
                                   "en": "Cc (contact ids, comma separated)"}, False),
}
"""收件人、抄送在表单里是文字控件（入参模型把逗号分隔的号转成列表）。"""

SEND_TITLES: dict[OutboundChannel, tuple[str, str]] = {
    "mail": ("发邮件", "Send an email"),
    "message": ("发消息", "Send a message"),
    "invite": ("发会议邀请", "Send a meeting invite"),
}
"""三条发送命令的标题。"""


def _recipient_overrides(model: type[BaseModel], *, to_required: bool) -> dict[str, FormField]:
    """这个入参模型里收件人、抄送两个字段的表单覆盖。"""
    out: dict[str, FormField] = {}
    for name, field in RECIPIENT_FIELDS.items():
        if name in model.model_fields:
            out[name] = replace(field, required=to_required and name == "to")
    return out


def _spec(name: str, model: type[BaseModel], handler: object, *, effect: EffectClass,
          change: Change, section: str, title: tuple[str, str], list_query: str,
          undoable: bool = True, facts: FactsHook | None = None,
          to_required: bool = False) -> CommandSpec:
    """登记一条对外命令：表单由入参模型导出，挂上这一栏的列表查询。"""
    form = replace(form_from_model(model, section=section,
                                   overrides=_recipient_overrides(model, to_required=to_required)),
                   list_query=list_query)
    return CommandSpec(name=name, input_model=model, handler=handler,  # type: ignore[arg-type]
                       form=form, effect=effect, title={"zh": title[0], "en": title[1]},
                       change=change, undoable=undoable, facts=facts)


def _draft_specs(ports: OutboundPorts) -> list[CommandSpec]:
    """建稿、改稿、丢稿：主人自己地盘里的改动。"""
    return [
        _spec("outbound.create_draft", CreateDraft, partial(commands.create_draft, ports),
              effect=EffectClass.OWNER_DOMAIN, change="create", section="connections",
              title=("拟一份对外的稿", "Draft a message"), list_query="outbound.drafts",
              to_required=True),
        _spec("outbound.edit_draft", EditDraft, partial(commands.edit_draft, ports),
              effect=EffectClass.OWNER_DOMAIN, change="modify", section="connections",
              title=("改拟稿", "Edit a draft"), list_query="outbound.drafts"),
        _spec("outbound.discard_draft", DraftRef, partial(commands.discard_draft, ports),
              effect=EffectClass.OWNER_DOMAIN, change="delete", section="connections",
              title=("丢掉拟稿", "Discard a draft"), list_query="outbound.drafts",
              undoable=False),
    ]


def _send_specs(ports: OutboundPorts) -> list[CommandSpec]:
    """三条发送：对外，声明 ``facts`` 钩子。"""
    return [
        _spec(f"outbound.send_{channel}", SendInput,
              sending.send_handler(ports, channel), effect=EffectClass.OUTWARD,
              change="create", section="connections", title=SEND_TITLES[channel],
              list_query="outbound.drafts", facts=sending.send_facts(ports, channel))
        for channel in ("mail", "message", "invite")
    ]


def _invite_specs(ports: OutboundPorts) -> list[CommandSpec]:
    """回邀请（承诺）与撤回邀请（对外）。"""
    return [
        _spec("outbound.respond_invite", RespondInvite, partial(replies.respond_invite, ports),
              effect=EffectClass.COMMITMENT, change="create", section="calendar",
              title=("回复会议邀请", "Reply to an invite"), list_query="outbound.invitations",
              facts=partial(replies.respond_facts, ports)),
        _spec("outbound.cancel_invite", DraftRef, partial(replies.cancel_invite, ports),
              effect=EffectClass.OUTWARD, change="delete", section="calendar",
              title=("撤回发出的邀请", "Withdraw a sent invite"), list_query="outbound.sent",
              facts=partial(replies.cancel_facts_hook, ports)),
    ]


def command_specs(ports: OutboundPorts) -> list[CommandSpec]:
    """八条命令。"""
    return [*_draft_specs(ports), *_send_specs(ports), *_invite_specs(ports)]


def query_specs(ports: OutboundPorts, *,
                refresh: Callable[[Scope], Awaitable[None]] | None = None) -> list[QuerySpec]:
    """三条查询；``refresh`` 是看邀请列表前读一次主日历（距上次够久时）。"""
    return [
        QuerySpec("outbound.drafts", DraftsParams, partial(views.drafts_query, ports)),
        QuerySpec("outbound.invitations", InvitationsParams,
                  partial(views.invitations_query, ports, refresh=refresh)),
        QuerySpec("outbound.sent", SentParams, partial(views.sent_query, ports)),
    ]


__all__ = ["command_specs", "query_specs"]
