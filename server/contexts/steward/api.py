"""管家对话的进程内协议：别的上下文与评测经它和管家说话；只依赖 ``domain/``。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.domain.claims import Claim
    from server.contexts.steward.domain.messages import Message, MessagePage
    from server.kernel.scope import Scope


@dataclass(frozen=True)
class UploadedFile:
    """主人随话上传的一个文件。"""

    name: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class ConversationReply:
    """一轮对话的结果：主人的话、管家的回复，以及核对过的主张。"""

    owner_message: Message
    reply: Message
    state: Literal["done", "working"]
    claims: tuple[Claim, ...]
    asks_owner: bool


class ConversationApi(Protocol):
    """进程内的对话入口。"""

    async def receive(self, scope: Scope, *, request_id: str, text: str,
                      files: Sequence[UploadedFile] = ()) -> ConversationReply:
        """收下一句话，至多等回执窗口：办完交回回复（``done``），没办完交回「在办」回执（``working``）。

        同一 ``request_id`` 重发交回同一轮的结果；不合格（空话、文件太多太大、request_id 不对）抛
        ``InvalidRequestError``。给 ``/v2/conversation/messages`` 用。
        """
        ...

    async def say(self, scope: Scope, text: str, *, request_id: str,
                  files: Sequence[UploadedFile] = ()) -> ConversationReply:
        """说一句话；进程内一律等这一轮办完（``state="done"``），给评测用。"""
        ...

    async def soul_is_default(self, scope: Scope) -> bool:
        """魂是否还是缺省（没被主人改过）。"""
        ...

    async def history(self, scope: Scope, *, before: str | None, limit: int) -> MessagePage:
        """翻以前的对话：``before`` 这条之前最近的 ``limit`` 条（正序）；不认识的 ``before`` 抛
        ``NotFoundError``。"""
        ...
