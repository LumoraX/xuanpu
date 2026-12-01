"""管家对话的进程内协议：别的上下文与评测经它和管家说话；只依赖 ``domain/``。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.domain.claims import Claim
    from server.contexts.steward.domain.messages import Message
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

    async def say(self, scope: Scope, text: str, *, request_id: str,
                  files: Sequence[UploadedFile] = ()) -> ConversationReply:
        """说一句话；进程内一律等这一轮办完（``state="done"``），给评测用。"""
        ...

    async def soul_is_default(self, scope: Scope) -> bool:
        """魂是否还是缺省（没被主人改过）。"""
        ...
